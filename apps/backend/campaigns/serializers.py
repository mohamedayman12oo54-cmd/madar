"""Input validation for both sides of campaigns. Nothing here trusts the client: every bound, every enum and the
shape of the JSON-valued settings are checked server-side, so a hostile body is a 400, never a 500 or bad data."""
import re

from rest_framework import serializers

from accounts.serializers import clean_phone

from .models import EXTRA_FIELDS, FIELD_MODES, MAX_REWARD_DAYS, MAX_TIERS, Campaign
from .services import taken

_CONTROL = re.compile(r"[\x00-\x1f\x7f\u200e\u200f\u202a-\u202e\u2066-\u2069]")
_SPACES = re.compile(r"\s+")
MAX_STUDENTS = 100_000


def clean_text(value):
    """Collapse whitespace and drop control / bidi-override characters (they can disguise a name in a CSV or a
    table). Typed text is otherwise kept exactly as the person wrote it."""
    return _SPACES.sub(" ", _CONTROL.sub(" ", value or "")).strip()


# ------------------------------------------------------------------ public form
class PublicApplicationSerializer(serializers.Serializer):
    """The teacher's form. Which optional fields exist (and which are required) comes from the campaign, passed in
    `context["campaign"]`; a field the campaign switched off is not even accepted."""

    name = serializers.CharField(max_length=150)
    phone = serializers.CharField(max_length=40)
    email = serializers.EmailField(max_length=254)
    # Honeypot: invisible to people, irresistible to form-filling bots. Anything in it = a bot (see the view).
    website = serializers.CharField(required=False, allow_blank=True, max_length=200)

    subject = serializers.CharField(max_length=100, required=False, allow_blank=True)
    stage = serializers.CharField(max_length=100, required=False, allow_blank=True)
    city = serializers.CharField(max_length=100, required=False, allow_blank=True)
    notes = serializers.CharField(max_length=500, required=False, allow_blank=True)
    students_count = serializers.IntegerField(min_value=0, max_value=MAX_STUDENTS, required=False, allow_null=True)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        modes = (self.context.get("campaign").extra_fields if self.context.get("campaign") else {}) or {}
        for key in EXTRA_FIELDS:
            mode = modes.get(key, "off")
            if mode == "off":
                self.fields.pop(key)
            elif mode == "required":
                self.fields[key].required = True
                self.fields[key].allow_blank = False
                self.fields[key].allow_null = False

    def validate_name(self, value):
        value = clean_text(value)
        if len(value) < 2:
            raise serializers.ValidationError("أدخل اسمك (حرفان على الأقل).")
        return value

    def validate_phone(self, value):
        return clean_phone(value)

    def validate_email(self, value):
        return value.strip().lower()

    def _text(self, value):
        return clean_text(value)

    validate_subject = validate_stage = validate_city = validate_notes = _text


# ------------------------------------------------------------------ team: create / edit
class CampaignWriteSerializer(serializers.ModelSerializer):
    class Meta:
        model = Campaign
        fields = ["title", "description", "capacity", "show_remaining", "reward_days", "reward_tiers",
                  "extra_fields", "opens_at", "closes_at", "success_title", "success_message", "closed_message"]
        extra_kwargs = {
            "title": {"min_length": 3, "max_length": 140},
            "description": {"required": False, "allow_blank": True, "max_length": 1500},
            "capacity": {"min_value": 1, "max_value": 100_000},
            "reward_days": {"min_value": 1, "max_value": MAX_REWARD_DAYS},
            "success_title": {"max_length": 120},
            "success_message": {"max_length": 1000},
            "closed_message": {"max_length": 500},
        }

    def validate_title(self, value):
        return clean_text(value)

    def validate_success_title(self, value):
        value = clean_text(value)
        if not value:
            raise serializers.ValidationError("اكتب عنوان رسالة النجاح.")
        return value

    def validate_success_message(self, value):
        value = value.strip()
        if not value:
            raise serializers.ValidationError("اكتب رسالة النجاح التي ستظهر للمعلّم.")
        return value

    def validate_capacity(self, value):
        if self.instance is not None:
            used = taken(self.instance)
            if value < used:
                raise serializers.ValidationError(
                    f"لا يمكن أن يقل العدد عن {used} (عدد المقاعد المحجوزة فعلًا). ألغِ بعض الطلبات أولًا.")
        return value

    def validate_extra_fields(self, value):
        if not isinstance(value, dict):
            raise serializers.ValidationError("صيغة الحقول غير صحيحة.")
        unknown = set(value) - set(EXTRA_FIELDS)
        if unknown:
            raise serializers.ValidationError("حقول غير معروفة.")
        out = {}
        for key in EXTRA_FIELDS:
            mode = value.get(key, "off")
            if mode not in FIELD_MODES:
                raise serializers.ValidationError("وضع حقل غير صحيح.")
            out[key] = mode
        return out

    def validate_reward_tiers(self, value):
        if not isinstance(value, list) or len(value) > MAX_TIERS:
            raise serializers.ValidationError(f"الحد الأقصى {MAX_TIERS} شرائح.")
        tiers = []
        for t in value:
            if not isinstance(t, dict):
                raise serializers.ValidationError("شريحة غير صحيحة.")
            ms, days = t.get("min_students"), t.get("days")
            ok = lambda v, hi: isinstance(v, int) and not isinstance(v, bool) and 1 <= v <= hi  # noqa: E731
            if not ok(ms, MAX_STUDENTS) or not ok(days, MAX_REWARD_DAYS):
                raise serializers.ValidationError("كل شريحة تحتاج عدد طلاب وعدد أيام صحيحين.")
            tiers.append({"min_students": ms, "days": days})
        tiers.sort(key=lambda t: t["min_students"])
        for a, b in zip(tiers, tiers[1:]):
            if a["min_students"] == b["min_students"]:
                raise serializers.ValidationError("لا يجوز تكرار حدّ عدد الطلاب في شريحتين.")
            if b["days"] <= a["days"]:
                raise serializers.ValidationError("كلما زاد عدد الطلاب يجب أن تزيد الأيام عن الشريحة السابقة.")
        return tiers

    def validate(self, attrs):
        get = lambda k, default=None: attrs.get(k, getattr(self.instance, k, default) if self.instance else default)  # noqa: E731
        tiers = get("reward_tiers", [])
        base = get("reward_days", 30)
        modes = get("extra_fields", {}) or {}
        if tiers:
            if modes.get("students_count", "off") == "off":
                raise serializers.ValidationError(
                    {"reward_tiers": "الشرائح تعتمد على عدد الطلاب. فعّل حقل «عدد الطلاب» في الفورم أولًا."})
            if tiers[0]["days"] <= base:
                raise serializers.ValidationError(
                    {"reward_tiers": "أيام أول شريحة يجب أن تزيد عن الأيام الأساسية للعرض."})
        opens, closes = get("opens_at"), get("closes_at")
        if opens and closes and closes <= opens:
            raise serializers.ValidationError({"closes_at": "وقت الإغلاق يجب أن يكون بعد وقت الفتح."})
        return attrs


class StatusSerializer(serializers.Serializer):
    status = serializers.ChoiceField(choices=[s for s in Campaign.Status.values if s != Campaign.Status.DRAFT])
