# Third-party notices

The Python runner uses the Python standard library. It invokes Docker CLI and an official Python image provided by the operator. The respective upstream distributions supply their own license notices.

OpenRouter is an external service used through its documented HTTPS API. No OpenRouter SDK or source code is incorporated.

The local API depends on FastAPI, Pydantic, and Uvicorn. PostgreSQL intake uses SQLAlchemy, Alembic, and Psycopg. HTTPX supports local API tests. Dependency distributions provide their own license notices. GitHub is an external service accessed through its public REST API.

The Studio uses Next.js 16.4.6 and React. Both are distributed under the MIT license. Their exact dependency versions and available license identifiers are recorded in the Studio's npm lockfile. The Linux development stack uses the upstream Docker, PostgreSQL, Python, and Node container distributions.

The [reference-repository record](docs/reference-repositories.md) describes the separately studied upstream projects.
