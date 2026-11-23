import re
from difflib import SequenceMatcher

from django.apps import apps

APP_LABEL = "All_Masters"

STOP_WORDS = {
    "a", "an", "the", "is", "are", "was", "were", "be", "been",
    "of", "for", "to", "in", "on", "at", "by", "from", "with",
    "and", "or", "but", "what", "which", "who", "where", "when",
    "how", "why", "show", "find", "give", "get", "fetch", "list",
    "display", "tell", "me", "please", "all", "available",
    "details", "detail", "information", "records", "record", "data",
    "having", "whose", "named", "called", "about", "related",
    "greater", "less", "than", "above", "below", "display",
    "provide", "return", "retrieve", "master", "masters",
    "everything", "everything", "fields", "field",
}


def normalize(value):
    """Normalize Django model names, field names and user questions."""
    value = str(value)

    # Split CamelCase and letter/digit boundaries.
    value = re.sub(r"([a-z])([A-Z])", r"\1 \2", value)
    value = re.sub(r"([A-Za-z])([0-9])", r"\1 \2", value)
    value = re.sub(r"([0-9])([A-Za-z])", r"\1 \2", value)

    return re.sub(r"[^a-zA-Z0-9]+", " ", value).lower().strip()


def singularize(word):
    """Handle common English plurals without a manual alias dictionary."""
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"

    if len(word) > 3 and word.endswith("sses"):
        return word[:-2]

    if len(word) > 3 and word.endswith("s") and not word.endswith("ss"):
        return word[:-1]

    return word


def question_words(question):
    words = normalize(question).split()

    return [
        singularize(word)
        for word in words
        if word not in STOP_WORDS and len(word) > 1
    ]


def get_master_metadata():
    """
    Automatically discover all concrete models and fields
    registered under All_Masters.
    """
    try:
        app_config = apps.get_app_config(APP_LABEL)
    except LookupError:
        return []

    metadata = []

    for model in app_config.get_models():
        if model._meta.proxy or model._meta.auto_created:
            continue

        fields = []

        for field in model._meta.concrete_fields:
            fields.append({
                "name": field.name,
                "label": str(field.verbose_name),
                "type": field.get_internal_type(),
                "primary_key": field.primary_key,
                "related_model": (
                    field.related_model.__name__
                    if field.is_relation and field.related_model
                    else None
                ),
            })

        metadata.append({
            "app_label": model._meta.app_label,
            "model_name": model.__name__,
            "model": model,
            "db_table": model._meta.db_table,
            "fields": fields,
        })

    return metadata


def similarity(left, right):
    """Calculate similarity between two names."""
    left = normalize(left)
    right = normalize(right)

    if not left or not right:
        return 0.0

    if left == right:
        return 1.0

    return SequenceMatcher(None, left, right).ratio()


def identify_model_names(question, available_models):
    """
    Rank models using their real Django model names.
    Does not require manually maintained model aliases.
    """
    q_words = set(question_words(question))

    if not q_words:
        return []

    metadata = get_master_metadata()
    metadata_by_name = {
        item["model_name"].lower(): item
        for item in metadata
    }

    generic_suffixes = {"model", "master", "api", "new"}
    scored = []

    for model_name in available_models:
        schema = metadata_by_name.get(model_name.lower())

        raw_model_words = question_words(model_name)
        model_words = set(raw_model_words) - generic_suffixes

        if not model_words:
            continue

        # Query coverage: how much of the user's subject matches?
        overlap = model_words.intersection(q_words)
        query_coverage = len(overlap) / len(q_words)
        model_coverage = len(overlap) / len(model_words)

        score = (
            70 * query_coverage
            + 30 * model_coverage
        )

        # Exact normalized model-name phrase gets a strong score.
        normalized_question = normalize(question)
        normalized_model = normalize(model_name)

        if normalized_model and normalized_model in normalized_question:
            score = 100

        if schema and overlap:
            field_words = set()

            for field in schema["fields"]:
                field_words.update(question_words(field["name"]))
                field_words.update(question_words(field["label"]))

            field_overlap = field_words.intersection(q_words)

            if field_overlap:
                score += min(5, len(field_overlap))

        if score > 0:
            scored.append((model_name, score))

    if not scored:
        return []

    scored.sort(key=lambda item: item[1], reverse=True)
    best_score = scored[0][1]

    # Keep equally strong or near-equally strong candidates.
    # This allows multiple models when their names genuinely match.
    return [
        name
        for name, score in scored
        if score >= best_score - 8
    ]


def identify_requested_fields(question, model_fields):
    """
    Identify fields using actual field names from the selected model.
    """
    q_words = set(question_words(question))
    normalized_question = normalize(question)
    requested = []

    for field_name in model_fields:
        normalized_field = normalize(field_name)
        field_words = set(question_words(field_name))

        if not normalized_field:
            continue

        # Exact field-name phrase.
        if normalized_field in normalized_question:
            requested.append(field_name)
            continue

        # All meaningful field words occur in the question.
        if field_words and field_words.issubset(q_words):
            requested.append(field_name)
            continue

        # Fuzzy matching for minor spelling differences.
        if any(
            similarity(word, field_word) >= 0.88
            for word in q_words
            for field_word in field_words
            if len(word) >= 4 and len(field_word) >= 4
        ):
            requested.append(field_name)

    if requested:
        return list(dict.fromkeys(requested))

    # If the user requests every field or complete details,
    # use the discovered schema instead of a fixed field list.
    detail_words = {"all", "everything", "details", "detail", "fields"}

    if detail_words.intersection(normalize(question).split()):
        return [
            field for field in model_fields
            if field.lower() != "id"
        ]

    return []


def extract_search_terms(question, model_names, requested_fields):
    """
    Remove generic words and already recognized schema names.
    Preserve potential record values and search terms.
    """
    excluded = set(STOP_WORDS)

    for name in model_names:
        excluded.update(question_words(name))

    for field in requested_fields:
        excluded.update(question_words(field))

    return [
        word
        for word in question_words(question)
        if word not in excluded
    ]
