from tenants.models import Tenant

IGNORED_SUBDOMAINS = {"localhost", "127.0.0.1", "www", "api"}


class TenantMiddleware:
    """
    4-tier ResolveTenant precedence:
      1. `X-Tenant-Slug` header
      2. `?tenant=<slug>` query parameter
      3. Host subdomain (`<slug>.skiptray.com`, excluding ignored subdomains)
      4. Default tenant fallback (`slug="default"`)
    """

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        slug = self._extract_slug(request) or "default"
        request.tenant = (
            Tenant.objects.select_related("settings")
            .filter(slug=slug.lower().strip())
            .first()
        )
        return self.get_response(request)

    def _extract_slug(self, request) -> str | None:
        header_slug = request.headers.get("X-Tenant-Slug")
        if header_slug and header_slug.strip():
            return header_slug.strip()

        query_slug = request.GET.get("tenant")
        if query_slug and query_slug.strip():
            return query_slug.strip()

        host = request.get_host().split(":")[0].lower().strip()
        if not host or host in {"localhost", "127.0.0.1"}:
            return None

        parts = host.split(".")
        if len(parts) >= 3 and host.endswith(".skiptray.com"):
            candidate = parts[0]
            if candidate and candidate not in IGNORED_SUBDOMAINS:
                return candidate
        elif len(parts) >= 2:
            candidate = parts[0]
            if candidate and candidate not in IGNORED_SUBDOMAINS:
                return candidate

        return None
