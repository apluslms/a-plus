from django.db import migrations, models

import lib.fields


class Migration(migrations.Migration):

    dependencies = [
        ('exercise', '0053_delete_learningobjectdisplay'),
    ]

    operations = [
        migrations.AddField(
            model_name='submission',
            name='base_grade',
            field=models.FloatField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name='submission',
            name='early_submission_bonus_applied',
            field=lib.fields.PercentField(blank=True, null=True),
        ),
    ]
