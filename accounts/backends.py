from django.contrib.auth.backends import ModelBackend
from django.contrib.auth import get_user_model


class EmailOrUsernameModelBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        UserModel = get_user_model()
        if username is None:
            username = kwargs.pop(UserModel.USERNAME_FIELD, None)

        if username and "@" in username:
            matches = list(
                UserModel._default_manager.filter(email__iexact=username)[:2]
            )
            if len(matches) > 1:
                return None
            if matches:
                username = matches[0].get_username()

        return super().authenticate(
            request,
            username=username,
            password=password,
            **kwargs,
        )
