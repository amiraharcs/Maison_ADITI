"""The control panel's JSON API, mounted at /api on the owner web app (engine/web/app.py).

schemas.py  the response shapes (Pydantic): the contract the panel frontend codes against
stats.py    reads the usage log; never calls a model, so dashboards cost nothing
routes.py   the endpoints
"""
