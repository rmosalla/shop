from contextvars import ContextVar

_current_user = ContextVar("audit_current_user", default=None)
_current_ip = ContextVar("audit_current_ip", default=None)


def set_context(user, ip):
    return _current_user.set(user), _current_ip.set(ip)


def reset_context(tokens):
    _current_user.reset(tokens[0])
    _current_ip.reset(tokens[1])


def current_user():
    user = _current_user.get()
    if user is not None and getattr(user, "is_authenticated", False):
        return user
    return None


def current_ip():
    return _current_ip.get()
