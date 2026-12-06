from django.db import migrations


def load(apps, schema_editor):
    from mentorship.content import ensure_default_content

    ensure_default_content(apps.get_model)


class Migration(migrations.Migration):
    dependencies = [
        ("mentorship", "0001_initial"),
        ("core", "0002_founder_education_founder_instagram_url_and_more"),
    ]

    operations = [migrations.RunPython(load, migrations.RunPython.noop)]
