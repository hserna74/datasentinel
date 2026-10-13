"""Registro modular de rutas de la aplicación."""

from .library import register_library_routes
from .photos import register_photo_routes
from .observability import register_observability_routes
from .configuration import register_configuration_routes


def register_routes(app, core):
    register_library_routes(app, core)
    register_photo_routes(app, core)
    register_observability_routes(app, core)
    register_configuration_routes(app, core)
