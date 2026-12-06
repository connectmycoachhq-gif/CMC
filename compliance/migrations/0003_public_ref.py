import secrets

from django.db import migrations, models

ALPHABET = "abcdefghjkmnpqrstuvwxyz23456789"


def fill(apps, schema_editor):
    AthleteRecord = apps.get_model("compliance", "AthleteRecord")
    for a in AthleteRecord.objects.filter(public_ref__isnull=True):
        a.public_ref = "".join(secrets.choice(ALPHABET) for _ in range(10))
        a.save(update_fields=["public_ref"])


class Migration(migrations.Migration):
    dependencies = [("compliance", "0002_backfill")]
    operations = [
        migrations.AddField(model_name="athleterecord", name="public_ref", field=models.CharField(
            editable=False, help_text="Opaque key for anonymous profile URLs, so the address never reveals a name.",
            max_length=12, null=True, unique=True)),
        migrations.RunPython(fill, migrations.RunPython.noop),
    ]
