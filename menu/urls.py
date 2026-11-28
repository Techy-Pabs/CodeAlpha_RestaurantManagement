from django.urls import path
from rest_framework.routers import SimpleRouter

from .views import CategoryViewSet, IngredientViewSet, MenuItemViewSet, MenuView, RecipeItemViewSet

app_name = "menu"

router = SimpleRouter()
router.register("menu/categories", CategoryViewSet, basename="category")
router.register("menu/items", MenuItemViewSet, basename="item")
router.register("menu/recipe-items", RecipeItemViewSet, basename="recipe-item")
router.register("ingredients", IngredientViewSet, basename="ingredient")

urlpatterns = [
    path("menu/", MenuView.as_view(), name="menu"),
    *router.urls,
]
