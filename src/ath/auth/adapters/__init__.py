"""Built-in auth adapters.

To add a new adapter:
1. Create a new module in this package (e.g. my_auth.py).
2. Subclass AuthAdapter and set `type_name`.
3. Decorate with @register_adapter.
4. Import it below (or ensure it's imported at startup).
"""

from .registry import ADAPTER_REGISTRY, register_adapter, get_adapter_class

# Import built-ins so they register themselves.
from . import api_key  # noqa: F401
from . import bearer_static  # noqa: F401
from . import oauth2_client_credentials  # noqa: F401
from . import oauth2_password  # noqa: F401
from . import jwt_signed  # noqa: F401
from . import session_login  # noqa: F401
from . import custom_token_exchange  # noqa: F401

__all__ = ["ADAPTER_REGISTRY", "register_adapter", "get_adapter_class"]
