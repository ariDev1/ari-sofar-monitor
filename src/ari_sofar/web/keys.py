from aiohttp import web

RUNTIME = web.AppKey("runtime", object)
ACCESS_TOKEN = web.AppKey("access_token", str)
BIND_HOST = web.AppKey("bind_host", str)
