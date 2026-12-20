#!/bin/sh
# The site container owns browser login. These variables would also mount
# a second Auth0 login page on the API, so they are dropped here even if
# a shared env file sets them.
unset AUTH0_DOMAIN AUTH0_CLIENT_ID AUTH0_CLIENT_SECRET AUTH0_SECRET APP_BASE_URL
exec "$@"
