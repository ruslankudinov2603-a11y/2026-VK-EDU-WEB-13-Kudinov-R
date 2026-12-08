import jwt
import requests
from django.conf import settings


def generate_centrifugo_token(user_id):
    token = jwt.encode(
        {'sub': str(user_id)},
        settings.CENTRIFUGO_TOKEN_SECRET,
        algorithm='HS256'
    )
    return token

def publish_new_answer(question_id, answer_text, author):
    response = requests.post(
        settings.CENTRIFUGO_API_URL,
        json={
            'method': 'publish',
            'params': {
                'channel': f'question:{question_id}',
                'data': {
                    'text': answer_text,
                    'author': author,
                },
            },
        },
        headers={
            'Authorization': f'apikey {settings.CENTRIFUGO_API_KEY}',
        },
    )

    response.raise_for_status()
    return response.json()