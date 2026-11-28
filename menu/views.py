from django.db.models import F, Prefetch, ProtectedError
from drf_spectacular.utils import (
    OpenApiParameter,
    OpenApiResponse,
    extend_schema,
    extend_schema_view,
)
from rest_framework import status, viewsets
from rest_framework.decorators import action
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from accounts.permissions import IsManager
from config.exceptions import Conflict

from . import stock
from .models import Ingredient, MenuCategory, MenuItem, RecipeItem
from .serializers import (
    CategorySerializer,
    IngredientSerializer,
    LowStockQuerySerializer,
    MenuItemSerializer,
    PublicCategorySerializer,
    RecipeItemSerializer,
    RestockSerializer,
    StockMovementSerializer,
)

BAD_INPUT = OpenApiResponse(description="Validation error.")
UNAUTHENTICATED = OpenApiResponse(description="Not logged in.")
NOT_MANAGER = OpenApiResponse(description="Not a manager.")
NOT_FOUND = OpenApiResponse(description="Not found.")
MANAGER_ERRORS = {401: UNAUTHENTICATED, 403: NOT_MANAGER}


def _docs(name, serializer, *, deletable=False, delete_conflict=None, **overrides):
    """Swagger docs for a manager-only ModelViewSet; overrides replace single actions."""
    detail = {**MANAGER_ERRORS, 404: NOT_FOUND}
    docs = {
        "list": extend_schema(
            summary=f"All {name}s, active or not (managers)",
            responses={200: serializer(many=True), **MANAGER_ERRORS},
        ),
        "retrieve": extend_schema(
            summary=f"One {name} (managers)", responses={200: serializer, **detail}
        ),
        "create": extend_schema(
            summary=f"Add a {name} (managers)",
            responses={201: serializer, 400: BAD_INPUT, **MANAGER_ERRORS},
        ),
        "update": extend_schema(
            summary=f"Replace a {name} (managers)",
            responses={200: serializer, 400: BAD_INPUT, **detail},
        ),
        "partial_update": extend_schema(
            summary=f"Change a {name} (managers)",
            responses={200: serializer, 400: BAD_INPUT, **detail},
        ),
    }
    if deletable:
        responses = {204: OpenApiResponse(description="Deleted."), **detail}
        if delete_conflict:
            responses[409] = OpenApiResponse(description=delete_conflict)
        docs["destroy"] = extend_schema(summary=f"Delete a {name} (managers)", responses=responses)
    docs.update(overrides)
    return extend_schema_view(**docs)


class DeactivateMixin:
    """Hide a category or dish without deleting it (orders keep pointing at it)."""

    def _deactivate(self):
        instance = self.get_object()
        instance.is_active = False
        instance.save(update_fields=["is_active"])
        return Response(self.get_serializer(self.get_queryset().get(pk=instance.pk)).data)


# --- public menu --------------------------------------------------------------


class MenuView(APIView):
    permission_classes = [AllowAny]
    authentication_classes = []

    @extend_schema(
        summary="The menu (public)",
        description="Active categories in position order, each with its active dishes. "
        "is_available is true only when every ingredient has enough stock for one portion.",
        responses={200: PublicCategorySerializer(many=True)},
    )
    def get(self, request):
        items = (
            MenuItem.objects.filter(is_active=True)
            .annotate(is_available=stock.available_expression())
            .order_by("name")
        )
        categories = MenuCategory.objects.filter(is_active=True).prefetch_related(
            Prefetch("items", queryset=items)
        )
        return Response(PublicCategorySerializer(categories, many=True).data)


# --- managing the menu --------------------------------------------------------


@_docs("category", CategorySerializer)
class CategoryViewSet(DeactivateMixin, viewsets.ModelViewSet):
    serializer_class = CategorySerializer
    permission_classes = [IsManager]
    queryset = MenuCategory.objects.all()
    http_method_names = ["get", "post", "put", "patch", "head", "options"]
    lookup_value_regex = r"\d+"

    @extend_schema(
        summary="Deactivate a category (managers)",
        description="Hides it and all its dishes from the menu. PATCH is_active=true to undo.",
        request=None,
        responses={200: CategorySerializer, **MANAGER_ERRORS, 404: NOT_FOUND},
    )
    @action(detail=True, methods=["post"])
    def deactivate(self, request, pk=None):
        return self._deactivate()


@_docs("dish", MenuItemSerializer)
class MenuItemViewSet(DeactivateMixin, viewsets.ModelViewSet):
    serializer_class = MenuItemSerializer
    permission_classes = [IsManager]
    http_method_names = ["get", "post", "put", "patch", "head", "options"]
    lookup_value_regex = r"\d+"

    def get_queryset(self):
        return (
            MenuItem.objects.select_related("category")
            .prefetch_related(
                Prefetch("recipe_items", RecipeItem.objects.select_related("ingredient"))
            )
            .annotate(is_available=stock.available_expression())
        )

    def _reload(self, serializer):
        # Fresh read so the response has is_available and the recipe.
        serializer.instance = self.get_queryset().get(pk=serializer.instance.pk)

    def perform_create(self, serializer):
        serializer.save()
        self._reload(serializer)

    def perform_update(self, serializer):
        serializer.save()
        self._reload(serializer)

    @extend_schema(
        summary="Deactivate a dish (managers)",
        description="Takes it off the menu and stops new orders. PATCH is_active=true to undo.",
        request=None,
        responses={200: MenuItemSerializer, **MANAGER_ERRORS, 404: NOT_FOUND},
    )
    @action(detail=True, methods=["post"])
    def deactivate(self, request, pk=None):
        return self._deactivate()


@_docs(
    "recipe line",
    RecipeItemSerializer,
    deletable=True,
    list=extend_schema(
        summary="Recipe lines (managers); filter with ?menu_item=",
        parameters=[OpenApiParameter("menu_item", int, description="Only this dish's recipe.")],
        responses={
            200: RecipeItemSerializer(many=True),
            400: OpenApiResponse(description="menu_item is not a whole number."),
            **MANAGER_ERRORS,
        },
    ),
)
class RecipeItemViewSet(viewsets.ModelViewSet):
    """How much of each ingredient one portion of a dish uses.

    A line can be deleted: it holds no history (orders record their own
    stock movements).
    """

    serializer_class = RecipeItemSerializer
    permission_classes = [IsManager]
    lookup_value_regex = r"\d+"

    def get_queryset(self):
        queryset = RecipeItem.objects.select_related("ingredient")
        if self.action == "list" and "menu_item" in self.request.query_params:
            raw = self.request.query_params["menu_item"]
            if not raw.isdigit():
                raise ValidationError({"menu_item": ["A dish id (a whole number)."]})
            queryset = queryset.filter(menu_item_id=int(raw))
        return queryset


# --- ingredients and stock ----------------------------------------------------


IN_USE = (
    "This ingredient is used in a recipe or has stock history, so it can't be deleted. "
    "Remove it from recipes first; ingredients with history stay for the record."
)


@_docs(
    "ingredient",
    IngredientSerializer,
    deletable=True,
    delete_conflict=IN_USE,
    list=extend_schema(
        summary="Ingredients (managers); ?low_stock=true for those running low",
        parameters=[LowStockQuerySerializer],
        responses={
            200: IngredientSerializer(many=True),
            400: OpenApiResponse(description="low_stock is not true or false."),
            **MANAGER_ERRORS,
        },
    ),
)
class IngredientViewSet(viewsets.ModelViewSet):
    serializer_class = IngredientSerializer
    permission_classes = [IsManager]
    queryset = Ingredient.objects.all()
    lookup_value_regex = r"\d+"

    def filter_queryset(self, queryset):
        if self.action != "list":
            return queryset
        query = LowStockQuerySerializer(data=self.request.query_params)
        query.is_valid(raise_exception=True)
        low = query.validated_data["low_stock"]
        if low is True:
            queryset = queryset.filter(stock_quantity__lte=F("low_stock_threshold"))
        elif low is False:
            queryset = queryset.filter(stock_quantity__gt=F("low_stock_threshold"))
        return queryset

    def perform_destroy(self, instance):
        try:
            instance.delete()
        except ProtectedError as exc:
            raise Conflict(IN_USE) from exc

    @extend_schema(
        summary="Add delivered stock (managers)",
        description="Adds quantity to the stock and records a restock movement, in one "
        "transaction with the ingredient row locked.",
        request=RestockSerializer,
        responses={
            200: IngredientSerializer,
            400: OpenApiResponse(description="quantity missing, not above 0, or too large."),
            **MANAGER_ERRORS,
            404: NOT_FOUND,
        },
    )
    @action(detail=True, methods=["post"], serializer_class=RestockSerializer)
    def restock(self, request, pk=None):
        self.get_object()  # 404 before validating the body
        body = RestockSerializer(data=request.data)
        body.is_valid(raise_exception=True)
        ingredient = stock.restock(int(pk), by=request.user, **body.validated_data)
        return Response(IngredientSerializer(ingredient).data, status=status.HTTP_200_OK)

    @extend_schema(
        summary="Stock history, newest first (managers)",
        responses={200: StockMovementSerializer(many=True), **MANAGER_ERRORS, 404: NOT_FOUND},
    )
    @action(detail=True, methods=["get"], serializer_class=StockMovementSerializer)
    def movements(self, request, pk=None):
        ingredient = self.get_object()
        movements = ingredient.movements.select_related("created_by").order_by("-created_at", "-pk")
        page = self.paginate_queryset(movements)
        return self.get_paginated_response(StockMovementSerializer(page, many=True).data)
