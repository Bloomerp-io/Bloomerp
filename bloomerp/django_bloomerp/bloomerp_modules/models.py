"""Expose this app's YAML models during Django model discovery."""

from django.apps import apps

from bloomerp.app_io.models import BloomerpModelIO

_models = BloomerpModelIO.load_app_models(apps.get_containing_app_config(__name__))
globals().update(_models)
__all__ = list(_models)
