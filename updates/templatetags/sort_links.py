from django import template

register = template.Library()


@register.simple_tag
def sort_url(request, key, param="sort"):
    query = request.GET.copy()
    current = query.get(param, "")
    query[param] = f"-{key}" if current == key else key
    query.pop("page", None)
    encoded = query.urlencode()
    return f"?{encoded}" if encoded else "?"


@register.simple_tag
def page_url(request, page_number):
    query = request.GET.copy()
    query["page"] = page_number
    encoded = query.urlencode()
    return f"?{encoded}" if encoded else "?"


@register.simple_tag
def sort_indicator(request, key, param="sort"):
    current = request.GET.get(param, "")
    if current == key:
        return "▲"
    if current == f"-{key}":
        return "▼"
    return ""


@register.filter
def table_distribution_version(value):
    return value if value in {"Сетевой (1)", "Сетевой (5)", "Сетевой (50)"} else ""


@register.filter
def get_item(mapping, key):
    if mapping is None:
        return None
    return mapping.get(key)
