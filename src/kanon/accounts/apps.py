from django.apps import AppConfig
from django.contrib.auth.signals import user_logged_in
from django.db.models.signals import pre_save


class AccountsConfig(AppConfig):
    name = "kanon.accounts"

    def ready(self) -> None:
        # Imported here: the modules need the models, which are loaded by now and not before.
        from kanon.accounts.login_throttle import drop_what_is_not_needed  # noqa: PLC0415 -- above
        from kanon.accounts.services import fix_session_end  # noqa: PLC0415 -- above

        pre_save.connect(drop_what_is_not_needed, sender="axes.AccessAttempt")
        user_logged_in.connect(fix_session_end)
