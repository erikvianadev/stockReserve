from drf_spectacular.extensions import OpenApiSerializerExtension


class OpenApiAnyOf:
    def __init__(self, component_name, serializers):
        self.component_name = component_name
        self.serializers = serializers


class OpenApiAnyOfExtension(OpenApiSerializerExtension):
    target_class = 'inventory.openapi_schemas.OpenApiAnyOf'

    def get_name(self, auto_schema, direction):
        return self.target.component_name

    def map_serializer(self, auto_schema, direction):
        return {
            'anyOf': [
                auto_schema.resolve_serializer(serializer, direction).ref
                for serializer in self.target.serializers
            ]
        }
