"""Give the built-in `admin` role the two new campaign permissions.

`super_admin` needs nothing: it always holds every permission in the catalog (control/access.py). Roles were seeded
into the database by 0002, so a permission added to the catalog later does not reach an existing `admin` role by
itself. Only that one system role is touched, additively; custom roles and per-person grants are never modified —
nobody's access widens except the built-in admin's, which already means "everything except role management".
"""
from django.db import migrations

NEW = ["campaigns.view", "campaigns.manage"]


def add(apps, schema_editor):
    Role = apps.get_model("control", "Role")
    for role in Role.objects.filter(key="admin", is_system=True):
        role.permissions = sorted(set(role.permissions or []) | set(NEW))
        role.save(update_fields=["permissions"])


def remove(apps, schema_editor):
    Role = apps.get_model("control", "Role")
    for role in Role.objects.filter(key="admin", is_system=True):
        role.permissions = sorted(set(role.permissions or []) - set(NEW))
        role.save(update_fields=["permissions"])


class Migration(migrations.Migration):
    dependencies = [("control", "0003_audit_log_immutable_in_database")]
    operations = [migrations.RunPython(add, remove)]
