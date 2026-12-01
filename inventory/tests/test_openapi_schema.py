from unittest.mock import patch

import yaml
from django.urls import resolve, reverse
from rest_framework.test import APIClient

from config.urls import DocumentedTokenObtainPairView, DocumentedTokenRefreshView
import pytest

@pytest.fixture(autouse=True)
def allow_localhost_for_openapi_tests(settings):
    settings.ALLOWED_HOSTS = [
        *settings.ALLOWED_HOSTS,
        'localhost',
    ]

EXPECTED_RESPONSES = {
    '/api/reservations/': {
        'post': {
            '200': 'Reservation',
            '201': 'Reservation',
            '400': ('DetailError', 'ReservationCreateValidationError'),
            '401': 'JWTAuthenticationError',
            '403': 'DetailError',
            '404': 'DetailError',
            '409': 'DetailError',
        },
    },
    '/api/reservations/{id}/': {
        'get': {
            '200': 'Reservation',
            '401': 'JWTAuthenticationError',
            '403': 'DetailError',
            '404': 'DetailError',
        },
    },
    '/api/reservations/{id}/confirm/': {
        'post': {
            '200': 'Reservation',
            '401': 'JWTAuthenticationError',
            '403': 'DetailError',
            '404': 'DetailError',
            '409': 'ReservationTransitionConflict',
            '500': 'DetailError',
        },
    },
    '/api/reservations/{id}/cancel/': {
        'post': {
            '200': 'Reservation',
            '401': 'JWTAuthenticationError',
            '403': 'DetailError',
            '404': 'DetailError',
            '409': 'ReservationTransitionConflict',
            '500': 'DetailError',
        },
    },
    '/api/auth/token/': {
        'post': {
            '200': 'TokenObtainPair',
            '400': ('DetailError', 'TokenObtainValidationError'),
            '401': 'DetailError',
        },
    },
    '/api/auth/token/refresh/': {
        'post': {
            '200': 'TokenRefresh',
            '400': ('DetailError', 'RefreshTokenValidationError'),
            '401': 'DetailCodeError',
        },
    },
    '/api/auth/logout/': {
        'post': {
            '204': None,
            '400': ('DetailError', 'RefreshTokenValidationError'),
            '401': 'JWTAuthenticationError',
            '403': 'DetailError',
        },
    },
}


def get_schema(client):
    response = client.get(reverse('schema'))

    assert response.status_code == 200
    return yaml.safe_load(response.content)


def assert_response_schema(schema, response, expected):
    if expected is None:
        assert 'content' not in response
        return

    response_schema = response['content']['application/json']['schema']
    if isinstance(expected, tuple):
        component_name = response_schema['$ref'].rsplit('/', 1)[-1]
        component = schema['components']['schemas'][component_name]
        assert 'oneOf' not in component
        assert component['anyOf'] == [
            {'$ref': f'#/components/schemas/{name}'}
            for name in expected
        ]
    else:
        assert response_schema == {'$ref': f'#/components/schemas/{expected}'}


def test_openapi_contract_covers_all_seven_api_endpoints():
    client = APIClient(HTTP_HOST='localhost')
    schema = get_schema(client)
    paths = schema['paths']

    assert set(paths) == set(EXPECTED_RESPONSES)
    for path, methods in EXPECTED_RESPONSES.items():
        for method, expected_responses in methods.items():
            operation = paths[path][method]
            assert operation.get('summary')
            assert operation.get('description')
            assert set(operation['responses']) == set(expected_responses)
            for code, expected_schema in expected_responses.items():
                assert_response_schema(
                    schema,
                    operation['responses'][code],
                    expected_schema,
                )


def test_openapi_preserves_request_schemas_idempotency_and_jwt_security():
    client = APIClient(HTTP_HOST='localhost')
    schema = get_schema(client)
    paths = schema['paths']

    request_schemas = {
        ('/api/reservations/', 'post'): 'ReservationCreate',
        ('/api/auth/token/', 'post'): 'TokenObtainPair',
        ('/api/auth/token/refresh/', 'post'): 'TokenRefresh',
        ('/api/auth/logout/', 'post'): 'Logout',
    }
    for (path, method), component in request_schemas.items():
        request_schema = (
            paths[path][method]['requestBody']['content']['application/json']['schema']
        )
        assert request_schema == {'$ref': f'#/components/schemas/{component}'}

    create_operation = paths['/api/reservations/']['post']
    idempotency_parameter = next(
        parameter
        for parameter in create_operation['parameters']
        if parameter['name'] == 'Idempotency-Key'
    )
    assert idempotency_parameter['in'] == 'header'
    assert idempotency_parameter['required'] is True

    protected_operations = [
        (path, method)
        for path, methods in EXPECTED_RESPONSES.items()
        for method in methods
        if path.startswith('/api/reservations/') or path == '/api/auth/logout/'
    ]
    for path, method in protected_operations:
        assert paths[path][method]['security'] == [{'jwtAuth': []}]

    for path in ('/api/auth/token/', '/api/auth/token/refresh/'):
        assert paths[path]['post'].get('security', []) == []

    assert schema['components']['securitySchemes']['jwtAuth'] == {
        'type': 'http',
        'scheme': 'bearer',
        'bearerFormat': 'JWT',
    }
    assert 'content' not in paths['/api/auth/logout/']['post']['responses']['204']


def test_authentication_error_contracts_match_runtime_responses():
    client = APIClient(HTTP_HOST='localhost')

    with patch('rest_framework_simplejwt.serializers.authenticate', return_value=None):
        obtain_response = client.post(
            reverse('authenticate'),
            {'username': 'invalid', 'password': 'invalid'},
            format='json',
        )

    refresh_response = client.post(
        reverse('refresh-token'),
        {'refresh': 'not-a-refresh-token'},
        format='json',
    )

    assert obtain_response.status_code == 401
    assert set(obtain_response.data) == {'detail'}
    assert refresh_response.status_code == 401
    assert set(refresh_response.data) == {'detail', 'code'}
    assert refresh_response.data['code'] == 'token_not_valid'


def test_jwt_parsing_errors_match_detail_error_schema():
    client = APIClient(HTTP_HOST='localhost')

    for route_name in ('authenticate', 'refresh-token'):
        response = client.generic(
            'POST',
            reverse(route_name),
            data=b'{',
            content_type='application/json',
        )

        assert response.status_code == 400
        assert set(response.data) == {'detail'}


def test_schema_and_swagger_ui_routes_are_accessible():
    client = APIClient(HTTP_HOST='localhost')

    schema_response = client.get(reverse('schema'))
    docs_response = client.get(reverse('swagger-ui'))

    assert schema_response.status_code == 200
    assert docs_response.status_code == 200
    assert 'SwaggerUIBundle' in docs_response.content.decode()
    assert (
        resolve(reverse('authenticate')).func.view_class
        is DocumentedTokenObtainPairView
    )
    assert (
        resolve(reverse('refresh-token')).func.view_class
        is DocumentedTokenRefreshView
    )

def test_jwt_error_code_is_optional():
    schema = get_schema(APIClient(HTTP_HOST='localhost'))

    error_schema = schema['components']['schemas']['DetailCodeError']

    assert 'detail' in error_schema['required']
    assert 'code' in error_schema['properties']
    assert 'code' not in error_schema.get('required', [])
