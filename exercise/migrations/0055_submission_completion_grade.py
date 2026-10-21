from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('exercise', '0054_submission_bonus_grade'),
    ]

    operations = [
        migrations.AddField(
            model_name='submission',
            name='completion_grade',
            field=models.IntegerField(blank=True, null=True),
        ),
    ]
