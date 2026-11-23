from rest_framework import serializers

class QuestionSerializer(serializers.Serializer):
    question = serializers.CharField(
        required = True,
        allow_blank=False,
        trim_whitespace=True,
        max_length=100,
    )

class AnswerSerializer(serializers.Serializer):
    success = serializers.BooleanField()
    question = serializers.CharField()
    answer = serializers.JSONField()