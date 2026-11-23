from django.apps import apps
from django.db.models import Q

from rest_framework import status
from rest_framework.decorators import api_view
from rest_framework.response import Response

from .serializers import QuestionSerializer
from .question_understanding import (
    identify_model_names,
    identify_requested_fields,
    extract_search_terms,
)

MAX_RESULTS = 50

EXCLUDED_APP_LABELS = {
    "admin",
    "auth",
    "contenttypes",
    "sessions",
    "rest_framework",
    "supplier_intelligence",
}

# Prefer these models when the question identifies these business entities.
PREFERRED_MODELS = {
    "supplier": ("All_Masters", "Item"),
    "customer": ("All_Masters", "Item"),
    "tax": ("All_Masters", "TaxDetails"),
    "item": ("All_Masters", "ItemTable"),
    "product": ("All_Masters", "ItemTable"),
}


def get_discovered_models():
    """Discover concrete business models from installed Django apps."""
    discovered = []

    for model in apps.get_models():
        app_label = model._meta.app_label

        if app_label in EXCLUDED_APP_LABELS:
            continue

        if model._meta.proxy or model._meta.auto_created:
            continue

        discovered.append({
            "app_label": app_label,
            "model_name": model.__name__,
            "model": model,
        })

    return discovered


def get_text_fields(model):
    """Return text fields that can be searched."""
    allowed_types = {
        "CharField",
        "TextField",
        "EmailField",
        "SlugField",
    }

    return [
        field.name
        for field in model._meta.concrete_fields
        if field.get_internal_type() in allowed_types
    ]


def get_field_value(record, field_name):
    """Convert model field values into JSON-compatible values."""
    value = getattr(record, field_name, None)

    if value is None or isinstance(value, (str, int, float, bool)):
        return value

    if hasattr(value, "isoformat"):
        return value.isoformat()

    return str(value)


def get_question_words(question):
    return set(
        question.lower()
        .replace("-", " ")
        .replace("_", " ")
        .replace(",", " ")
        .replace("?", " ")
        .replace(".", " ")
        .replace(":", " ")
        .split()
    )


def has_any_word(question_words, words):
    return bool(question_words.intersection(words))


def get_entity_type(question_words):
    """Identify the business entity requested by the user."""
    if has_any_word(
        question_words,
        {"supplier", "suppliers", "vendor", "vendors"},
    ):
        return "supplier"

    if has_any_word(question_words, {"customer", "customers"}):
        return "customer"

    if has_any_word(
        question_words,
        {"tax", "gst", "cgst", "sgst", "igst", "hsn"},
    ):
        return "tax"

    if has_any_word(
        question_words,
        {"item", "items", "product", "products"},
    ):
        return "item"

    return None


def get_preferred_model(discovered, entity_type):
    """Find the preferred model without confusing same-named models."""
    preferred = PREFERRED_MODELS.get(entity_type)

    if not preferred:
        return None

    app_label, model_name = preferred

    for info in discovered:
        if (
            info["app_label"].lower() == app_label.lower()
            and info["model_name"].lower() == model_name.lower()
        ):
            return info

    return None


def get_output_fields(model, requested_fields):
    """Choose requested fields, or useful fields for a record search."""
    model_fields = [
        field.name
        for field in model._meta.concrete_fields
        if not field.primary_key
    ]

    valid_requested = [
        name for name in requested_fields if name in model_fields
    ]

    if valid_requested:
        return valid_requested

    # Keep search results readable when the question identifies a record
    # but does not explicitly request a particular field.
    preferred_names = [
        "Name",
        "name",
        "Name_Description",
        "type",
        "Contact_No",
        "Email_Id",
        "GST_No",
        "Vendor_Code",
        "part_no",
    ]

    output_fields = [
        name for name in preferred_names if name in model_fields
    ]

    if not output_fields:
        output_fields = model_fields[:15]

    return output_fields[:15]


def apply_entity_filter(queryset, model, entity_type):
    """Filter supplier/customer records using the actual model fields."""
    field_names = {
        field.name for field in model._meta.concrete_fields
    }

    if entity_type not in {"supplier", "customer"}:
        return queryset

    # This ERP stores party records in All_Masters.Item.
    if (
        model._meta.app_label == "All_Masters"
        and model.__name__ == "Item"
        and "type" in field_names
    ):
        required_type = (
            "Supplier" if entity_type == "supplier" else "Customer"
        )
        return queryset.filter(type__icontains=required_type)

    return queryset


def apply_search_terms(queryset, text_fields, search_terms):
    """Search dynamically across the selected model's text fields."""
    if not text_fields or not search_terms:
        return queryset

    for term in search_terms:
        term_query = Q()

        for field_name in text_fields:
            term_query |= Q(**{f"{field_name}__icontains": term})

        queryset = queryset.filter(term_query)

    return queryset


def make_response(
    question,
    answer,
    message,
    http_status=status.HTTP_200_OK,
):
    return Response(
        {
            "success": http_status == status.HTTP_200_OK,
            "question": question,
            "answer": answer,
            "message": message,
        },
        status=http_status,
    )


@api_view(["POST"])
def question_answer_api(request):
    serializer = QuestionSerializer(data=request.data)

    if not serializer.is_valid():
        return Response(
            {
                "success": False,
                "answer": [],
                "message": "Please provide a valid question.",
                "errors": serializer.errors,
            },
            status=status.HTTP_400_BAD_REQUEST,
        )

    question = serializer.validated_data["question"].strip()

    try:
        discovered = get_discovered_models()

        if not discovered:
            return make_response(
                question,
                [],
                "No searchable business models are installed.",
            )

        question_words = get_question_words(question)
        entity_type = get_entity_type(question_words)

        available_models = list(
            dict.fromkeys(
                info["model_name"] for info in discovered
            )
        )

        selected_names = identify_model_names(
            question,
            available_models,
        )

        # Prefer the correct ERP model for known business entities.
        preferred_info = get_preferred_model(discovered, entity_type)

        if preferred_info:
            selected_names = [preferred_info["model_name"]]

        # Keep only the selected model names that exist in discovery.
        selected_names = list(dict.fromkeys(selected_names))

        if not selected_names:
            return make_response(
                question,
                [],
                "Could not identify a model. Try mentioning a business "
                "entity or field, such as supplier, item, GST, email, "
                "contact number, or description.",
            )

        results = []

        for model_name in selected_names:
            matching_infos = [
                info
                for info in discovered
                if info["model_name"] == model_name
            ]

            # Prefer All_Masters if duplicate model class names exist.
            matching_infos.sort(
                key=lambda info: (
                    info["app_label"] != "All_Masters"
                )
            )

            for info in matching_infos:
                model = info["model"]

                model_fields = [
                    field.name
                    for field in model._meta.concrete_fields
                ]

                requested_fields = identify_requested_fields(
                    question,
                    model_fields,
                )

                # If a question names a business entity but no explicit
                # output field, still allow a record search.
                output_fields = get_output_fields(
                    model,
                    requested_fields,
                )

                queryset = model.objects.all()

                queryset = apply_entity_filter(
                    queryset,
                    model,
                    entity_type,
                )

                # "Show supplier types" asks for distinct type values.
                if (
                    entity_type == "supplier"
                    and has_any_word(
                        question_words,
                        {"type", "types", "category", "categories"},
                    )
                    and "type" in model_fields
                    and model._meta.app_label == "All_Masters"
                    and model.__name__ == "Item"
                ):
                    values = (
                        queryset.exclude(type__isnull=True)
                        .exclude(type="")
                        .values_list("type", flat=True)
                        .distinct()[:MAX_RESULTS]
                    )

                    for value in values:
                        row = {"type": value}
                        if row not in results:
                            results.append(row)

                    continue

                # Search using words that remain after removing recognised
                # entity and field terminology.
                search_terms = extract_search_terms(
                    question,
                    selected_names,
                    requested_fields,
                )

                queryset = apply_search_terms(
                    queryset,
                    get_text_fields(model),
                    search_terms,
                )

                for record in queryset.distinct()[:MAX_RESULTS]:
                    row = {
                        field_name: get_field_value(
                            record,
                            field_name,
                        )
                        for field_name in output_fields
                    }

                    if row and row not in results:
                        results.append(row)

                    if len(results) >= MAX_RESULTS:
                        break

                if results or len(results) >= MAX_RESULTS:
                    break

            if len(results) >= MAX_RESULTS:
                break

        return make_response(
            question,
            results,
            (
                "Matching records found."
                if results
                else "No matching records found. Check the question, "
                "requested fields, or available database records."
            ),
        )

    except Exception as exc:
        print("Supplier Intelligence API error:", repr(exc))

        return make_response(
            question,
            [],
            "Unable to process the question. Check the server console "
            "for the error details.",
            status.HTTP_500_INTERNAL_SERVER_ERROR,
        )
