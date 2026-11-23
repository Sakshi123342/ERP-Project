from django.urls import path
from .views import question_answer_api
urlpatterns = [
        path(
        "question-answer/",
        question_answer_api,
        name="question_answer_api",
    ),
        
]