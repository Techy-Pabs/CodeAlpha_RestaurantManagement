from datetime import datetime

from rest_framework import serializers

from . import booking
from .models import MAX_SEATS, Reservation, ReservationStatus, Table

PARTY_TOO_BIG = f"Our largest table seats {MAX_SEATS}. Please call us for bigger groups."


def party_size_field(**kwargs):
    return serializers.IntegerField(
        min_value=1,
        max_value=MAX_SEATS,
        error_messages={"max_value": PARTY_TOO_BIG},
        **kwargs,
    )


class TableSerializer(serializers.ModelSerializer):
    class Meta:
        model = Table
        fields = ["id", "number", "seats"]
        read_only_fields = fields


# --- availability -------------------------------------------------------------


class AvailabilityQuerySerializer(serializers.Serializer):
    date = serializers.DateField(
        input_formats=["%Y-%m-%d"], help_text="Restaurant-time date, YYYY-MM-DD."
    )
    party_size = party_size_field()
    time = serializers.TimeField(
        input_formats=["%H:%M"],
        required=False,
        help_text="Optional start time, HH:MM. Without it, every bookable slot that day.",
    )

    def validate_date(self, value):
        error = booking.date_error(value)
        if error:
            raise serializers.ValidationError(error)
        return value

    def validate(self, attrs):
        if "time" in attrs:
            starts_at = datetime.combine(
                attrs["date"], attrs["time"], tzinfo=booking.restaurant_tz()
            )
            error = booking.start_error(starts_at)
            if error:
                raise serializers.ValidationError({"time": [error]})
            attrs["starts_at"] = starts_at
        return attrs


class SlotSerializer(serializers.Serializer):
    time = serializers.CharField(help_text="Start time, HH:MM restaurant time.")
    starts_at = serializers.DateTimeField()
    ends_at = serializers.DateTimeField()
    tables = TableSerializer(many=True, help_text="Free tables that fit, smallest first.")


class AvailabilitySerializer(serializers.Serializer):
    date = serializers.DateField()
    party_size = serializers.IntegerField()
    duration_minutes = serializers.IntegerField()
    slots = SlotSerializer(
        many=True,
        help_text="With ?time=: that one slot (tables may be empty). "
        "Without: every slot with at least one free table.",
    )


# --- reservations -------------------------------------------------------------


class ReservationSerializer(serializers.ModelSerializer):
    table = TableSerializer(read_only=True)

    class Meta:
        model = Reservation
        fields = [
            "id",
            "table",
            "party_size",
            "starts_at",
            "ends_at",
            "status",
            "note",
            "created_at",
        ]
        read_only_fields = fields


class CustomerSerializer(serializers.Serializer):
    id = serializers.IntegerField()
    username = serializers.CharField()


class StaffReservationSerializer(ReservationSerializer):
    customer = CustomerSerializer(read_only=True)

    class Meta(ReservationSerializer.Meta):
        fields = ["id", "customer", *ReservationSerializer.Meta.fields[1:]]
        read_only_fields = fields


class ReservationCreateSerializer(serializers.Serializer):
    party_size = party_size_field()
    starts_at = serializers.DateTimeField(
        help_text="On a slot boundary, e.g. 2026-12-24T19:00:00+01:00. "
        "Without an offset it is read as Lagos time."
    )
    note = serializers.CharField(max_length=300, required=False, allow_blank=True, default="")

    def validate_starts_at(self, value):
        error = booking.start_error(value)
        if error:
            raise serializers.ValidationError(error)
        return value


class ReservationListQuerySerializer(serializers.Serializer):
    date = serializers.DateField(input_formats=["%Y-%m-%d"], required=False)
    status = serializers.ChoiceField(choices=ReservationStatus.choices, required=False)


class ReservationStatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(
        choices=ReservationStatus.choices, help_text="completed or no_show."
    )
