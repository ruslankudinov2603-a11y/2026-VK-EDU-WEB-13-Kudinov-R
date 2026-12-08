from django.shortcuts import render, get_object_or_404, redirect
from django.contrib.auth import authenticate, login as auth_login
from django.contrib import messages
from django.utils.http import url_has_allowed_host_and_scheme
from django.contrib.auth import logout as auth_logout
from django.contrib.auth.decorators import login_required
from django.http import JsonResponse
from django.views.decorators.http import require_POST
from questions.models import Question, Answer, Tag, QuestionLike, AnswerLike
from .pagination import paginate
from .forms import RegistrationForm, ProfileForm, QuestionForm, AnswerForm
from core.models import Profile
from django.core.cache import cache
from datetime import timedelta
from django.utils import timezone
from django.db.models import Count, Q, F
from django.contrib.auth.models import User
from .centrifugo import generate_centrifugo_token
from questions.tasks import send_new_answer_notification, send_new_answer_email
from django.contrib.postgres.search import SearchVector, SearchQuery

def index(request):
    questions = Question.objects.newest().select_related('author').prefetch_related('tags')
    page_obj = paginate(questions, request)
    return render(request, 'core/index.html', {
        'questions': page_obj,
        'page_obj': page_obj,
        'top_tags': get_top_tags(),
        'best_members': get_best_members(),
    })


def login(request):
    next_url = request.POST.get('next') or request.GET.get('next') or '/'

    if not url_has_allowed_host_and_scheme(
        next_url,
        allowed_hosts={request.get_host()},
        require_https=request.is_secure(),
    ):
        next_url = '/'

    if request.method == 'POST':
        username = request.POST.get('username', '').strip()
        password = request.POST.get('password', '')
        user = authenticate(request, username=username, password=password)

        if user is not None:
            auth_login(request, user)
            return redirect(next_url)

        messages.error(request, 'Неверный логин или пароль.')
    return render(request, 'core/login.html', {'next': next_url})


def logout(request):
    auth_logout(request)
    return redirect(request.META.get('HTTP_REFERER', '/'))

def signup(request):
    if request.method == 'POST':
        form = RegistrationForm(request.POST)

        if form.is_valid():
            user = form.save()
            Profile.objects.create(user=user)
            messages.success(request, 'Регистрация прошла успешно!')
            return redirect('login')
    else:
        form = RegistrationForm()

    return render(request, 'core/signup.html', {'form': form})


@login_required
def profile(request):
    profile = request.user.profile

    if request.method == 'POST':
        profile_form = ProfileForm(
            request.POST,
            request.FILES,
            instance=profile
        )
        user_data = {
            'email': request.POST.get('email', ''),
            'first_name': request.POST.get('first_name', ''),
            'last_name': request.POST.get('last_name', ''),
        }

        if profile_form.is_valid():
            request.user.first_name = user_data['first_name'].strip()
            request.user.last_name = user_data['last_name'].strip()
            request.user.email = user_data['email'].strip()
            request.user.save()

            profile_form.save()
            messages.success(request, 'Профиль успешно обновлён!')
            return redirect('profile')

    else:
        profile_form = ProfileForm(instance=profile)
        user_data = {
            'email': request.user.email,
            'first_name': request.user.first_name,
            'last_name': request.user.last_name,
        }

    return render(request, 'core/profile.html', {
        'profile_form': profile_form,
        'profile': profile,
        'user_data': user_data,
    })


def hot(request):
    questions = Question.objects.popular().select_related('author').prefetch_related('tags')
    page_obj = paginate(questions, request)
    return render(request, 'core/hot.html', {
        'questions': page_obj,
        'page_obj': page_obj,
        'top_tags': get_top_tags(),
        'best_members': get_best_members(),
    })


def tag(request, tag_name):
    tag = get_object_or_404(Tag, slug=tag_name)
    questions = tag.questions.with_counts().select_related('author').prefetch_related('tags')
    questions = questions.order_by('-created_at')
    page_obj = paginate(questions, request)
    return render(request, 'core/tag.html', {
        'questions': page_obj,
        'page_obj': page_obj,
        'tag_name': tag.name,
        'top_tags': get_top_tags(),
        'best_members': get_best_members(),
    })

def search(request):
    query = request.GET.get('q', '').strip()

    questions = Question.objects.none()

    if query:
        search_vector = SearchVector('title', weight='A') + SearchVector('text', weight='B')
        search_query = SearchQuery(query)

        questions = (
            Question.objects
            .annotate(search=search_vector)
            .filter(search=search_query)
            .select_related('author')
            .prefetch_related('tags')
            .order_by('-created_at')
        )

    page_obj = paginate(questions, request)

    return render(request, 'core/search.html', {
        'questions': page_obj,
        'page_obj': page_obj,
        'query': query,
        'top_tags': get_top_tags(),
        'best_members': get_best_members(),
    })

def search_suggestions(request):
    query = request.GET.get('q', '').strip()

    if not query:
        return JsonResponse({'results': []})

    search_vector = SearchVector('title') + SearchVector('text')
    search_query = SearchQuery(query)

    questions = (
        Question.objects
        .annotate(search=search_vector)
        .filter(search=search_query)
        .values('id', 'title')[:5]
    )

    return JsonResponse({'results': list(questions)})

@login_required
def ask(request):
    if request.method == 'POST':
        form = QuestionForm(request.POST)

        if form.is_valid():
            question = form.save(commit=False)
            question.author = request.user
            question.save()
            form.save_m2m()
            return redirect('question', question_id=question.id)
    else:
        form = QuestionForm()

    return render(request, 'questions/ask.html', {'form': form})


def question(request, question_id):
    question = get_object_or_404(
        Question.objects.select_related('author').prefetch_related(
            'tags', 'answers__author'
        ),
        id=question_id
    )

    if request.method == 'POST' and request.user.is_authenticated:
        form = AnswerForm(request.POST)

        if form.is_valid():
            answer = form.save(commit=False)
            answer.question = question
            answer.author = request.user
            answer.save()

            send_new_answer_notification.delay(
                question.id,
                answer.text,
                request.user.username
            )
            send_new_answer_email.delay(question.id, answer.id)

            return redirect(
                f"{redirect('question', question_id=question.id).url}#answer-{answer.id}"
            )
    else:
        form = AnswerForm()

    question.likes_count = question.likes.filter(value=1).count()
    question.dislikes_count = question.likes.filter(value=-1).count()

    answers = question.answers.all().order_by('-created_at')

    for answer in answers:
        answer.likes_count = answer.likes.filter(value=1).count()
        answer.dislikes_count = answer.likes.filter(value=-1).count()

    page_obj = paginate(answers, request)

    return render(request, 'questions/question.html', {
        'question': question,
        'answers': page_obj,
        'page_obj': page_obj,
        'form': form,
        'centrifugo_token': generate_centrifugo_token(request.user.id)
        if request.user.is_authenticated else '',
    })


@require_POST
@login_required
def question_like(request, question_id):
    question = get_object_or_404(Question, id=question_id)

    value = int(request.POST.get('value', 1))

    if value not in (1, -1):
        return JsonResponse({'error': 'Некорректный голос'}, status=400)

    vote, created = QuestionLike.objects.get_or_create(
        user=request.user,
        question=question,
        defaults={'value': value}
    )

    if not created:
        if vote.value == value:
            vote.delete()
        else:
            vote.value = value
            vote.save(update_fields=['value'])

    return JsonResponse({
        'likes_count': question.likes.filter(value=1).count(),
        'dislikes_count': question.likes.filter(value=-1).count(),
    })

@require_POST
@login_required
def answer_like(request, answer_id):
    answer = get_object_or_404(Answer, id=answer_id)

    value = int(request.POST.get('value', 1))

    if value not in (1, -1):
        return JsonResponse({'error': 'Некорректный голос'}, status=400)

    vote, created = AnswerLike.objects.get_or_create(
        user=request.user,
        answer=answer,
        defaults={'value': value}
    )

    if not created:
        if vote.value == value:
            vote.delete()
        else:
            vote.value = value
            vote.save(update_fields=['value'])

    return JsonResponse({
        'likes_count': answer.likes.filter(value=1).count(),
        'dislikes_count': answer.likes.filter(value=-1).count(),
    })


@require_POST
@login_required
def mark_correct(request, answer_id):
    answer = get_object_or_404(Answer, id=answer_id)

    if answer.question.author != request.user:
        return JsonResponse({
            'success': False,
            'error': 'Нет прав на изменение этого ответа.'
        }, status=403)

    answer.is_correct = not answer.is_correct
    answer.save(update_fields=['is_correct'])

    return JsonResponse({
        'success': True,
        'is_correct': answer.is_correct,
    })


def get_top_tags():
    top_tags = cache.get('top_tags')

    if top_tags is None:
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

    return top_tags


def get_best_members():
    best_members = cache.get('best_members')

    if best_members is None:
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

    return best_members