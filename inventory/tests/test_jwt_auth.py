import pytest
from rest_framework.test import APIClient
from django.contrib.auth import get_user_model
from django.urls import reverse

@pytest.mark.django_db
def test_refresh_token_rotation_blacklists_old_token():
    client = APIClient()

    User = get_user_model()

    User.objects.create_user(
        username='admin_test',
        password='password_test',
    )

    url_authenticate = reverse('authenticate')

    response_01 = client.post(url_authenticate, data={'username': 'admin_test', 'password': 'password_test'}, format='json')

    assert response_01.status_code == 200
    assert 'access' in response_01.data
    assert 'refresh' in response_01.data

    refresh_token_a = response_01.data['refresh']

    url_refresh = reverse('refresh-token')

    response_02 = client.post(url_refresh, data={'refresh': refresh_token_a}, format='json')

    assert response_02.status_code == 200
    assert 'access' in response_02.data
    assert 'refresh' in response_02.data

    refresh_token_b = response_02.data['refresh']

    assert refresh_token_a != refresh_token_b

    response_03 = client.post(url_refresh, data={'refresh': refresh_token_a}, format='json')

    assert response_03.status_code == 401

    response_04 = client.post(url_refresh, data={'refresh': refresh_token_b}, format='json')

    assert response_04.status_code == 200
    assert 'access' in response_04.data
    assert 'refresh' in response_04.data

    refresh_token_c = response_04.data['refresh']

    assert refresh_token_c != refresh_token_b