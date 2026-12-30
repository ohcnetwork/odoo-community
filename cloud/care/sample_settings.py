"""Only for loading the sample data: Care refuses to do that with its production settings. Never serve with these."""

from .deployment import *  # noqa: F403

DEBUG = True
IS_PRODUCTION = False
