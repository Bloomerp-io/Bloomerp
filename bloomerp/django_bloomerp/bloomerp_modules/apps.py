from bloomerp.config.definition import BloomerpAppConfig, BloomerpAppI18nSettings


class BloomerpModulesConfig(BloomerpAppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'bloomerp_modules'
    bloomerp_i18n = BloomerpAppI18nSettings(source_language="en")

    def ready(self):
        from . import views
