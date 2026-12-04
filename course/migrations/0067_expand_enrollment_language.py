from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('course', '0066_coursemodule_early_submission_bonus'),
    ]

    operations = [
        migrations.AlterField(
            model_name='enrollment',
            name='language',
            field=models.CharField(blank=True, default='', max_length=30, verbose_name='LABEL_LANGUAGE'),
        ),
    ]
