from django.apps import apps

def discover_models(app_label="All_Masters"):
    """
    Discover models and their concrete fields
    from the selected Django app.
    """

    discovered_models = []

    app_config = apps.get_app_config(app_label)

    for model in app_config.get_models():
        fields = []

        for field in model._meta.get_fields():
            if not getattr(field, "concrete", False):
                continue

            fields.append({
                "name": field.name,
                "type": field.get_internal_type(),
                "primary_key": field.primary_key,
                "related_model": (
                    field.related_model.__name__
                    if field.is_relation and field.related_model
                    else None
                ),
            })

        discovered_models.append({
            "app_label": model._meta.app_label,
            "model_name": model.__name__,
            "db_table": model._meta.db_table,
            "fields": fields,
        })

    return discovered_models
