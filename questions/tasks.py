from celery import shared_task
from django.core.cache import cache
from django.utils import timezone
from datetime import timedelta
from django.contrib.auth.models import User
from django.db.models import Sum, Q, Count , F
from .models import Tag
from core.centrifugo import publish_new_answer
from django.core.mail import send_mail

@shared_task
def update_top_tags():
    three_months_ago = timezone.now() - timedelta(days=90)

    top_tags = list(
        Tag.objects.filter(
            questions__created_at__gte=three_months_ago
        )
        .annotate(
            questions_count=Count('questions', distinct=True)
        )
        .order_by('-questions_count')[:10]
        .values('name', 'slug', 'questions_count')
    )

    cache.set('top_tags', top_tags, timeout=None)

@shared_task
def update_best_members():
    week_ago = timezone.now() - timedelta(days=7)

    best_members = list(
        User.objects.annotate(
            question_score=Count(
                'questions__likes',
                filter=Q(
                    questions__created_at__gte=week_ago,
                    questions__likes__value=1
                ),
                distinct=True
            ),
            answer_score=Count(
                'answers__likes',
                filter=Q(
                    answers__created_at__gte=week_ago,
                    answers__likes__value=1
                ),
                distinct=True
            )
        )
        .annotate(
            total_likes=F('question_score') + F('answer_score')
        )
        .filter(total_likes__gt=0)
        .order_by('-total_likes')[:10]
        .values('id', 'username', 'total_likes')
    )

    cache.set('best_members', best_members, timeout=None)


@shared_task
def send_new_answer_notification(question_id, answer_text, author):
    publish_new_answer(question_id, answer_text, author)

@shared_task
def send_new_answer_email(question_id, answer_id):
    from .models import Question, Answer

    question = Question.objects.select_related('author').get(id=question_id)
    answer = Answer.objects.select_related('author').get(id=answer_id)

    if question.author.email:
        send_mail(
            subject=f'Новый ответ на ваш вопрос: {question.title}',
            message=f'{answer.author.username} ответил на ваш вопрос:\n\n{answer.text}',
            from_email=None,
            recipient_list=[question.author.email],
        )