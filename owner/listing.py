"""One list page for every owner table: search, filters, date range and CSV export (F-10)."""
import csv

from django.core.paginator import Paginator
from django.db.models import Q
from django.http import HttpResponse
from django.shortcuts import render
from django.utils import timezone
from django.utils.dateparse import parse_date

from core.audit import audit


class Col:
    def __init__(self, label, value, link=None, css=""):
        self.label, self.value, self.link, self.css = label, value, link, css

    def cell(self, obj):
        v = self.value(obj) if callable(self.value) else _attr(obj, self.value)
        href = self.link(obj) if self.link else None
        return {"text": "" if v is None else v, "href": href, "css": self.css}


def _attr(obj, path):
    for part in path.split("__"):
        obj = getattr(obj, part, None)
        if obj is None:
            return None
        if callable(obj):
            obj = obj()
    return obj


def listing(request, *, title, qs, columns, search=(), filters=(), date_field=None, csv_name="export", row_link=None,
            intro="", actions=None):
    q = request.GET.get("q", "").strip()
    if q and search:
        cond = Q()
        for f in search:
            cond |= Q(**{f"{f}__icontains": q})
        qs = qs.filter(cond)
    for f in filters:
        v = request.GET.get(f["name"])
        if v and not f.get("virtual"):  # virtual filters are applied by the view itself
            if v in ("yes", "no") and f.get("bool"):
                v = v == "yes"
            qs = qs.filter(**{f["lookup"]: v})
    if date_field:
        d1, d2 = parse_date(request.GET.get("from") or ""), parse_date(request.GET.get("to") or "")
        if d1:
            qs = qs.filter(**{f"{date_field}__date__gte": d1})
        if d2:
            qs = qs.filter(**{f"{date_field}__date__lte": d2})
    qs = qs.distinct()
    if request.GET.get("export") == "csv":
        audit(request, f"Exported {title} as CSV", details=request.GET.urlencode())
        resp = HttpResponse(content_type="text/csv")
        resp["Content-Disposition"] = f'attachment; filename="{csv_name}-{timezone.localdate():%Y%m%d}.csv"'
        w = csv.writer(resp)
        w.writerow([c.label for c in columns])
        for obj in qs.iterator():
            w.writerow([_plain(c.cell(obj)["text"]) for c in columns])
        return resp
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    rows = [{"cells": [c.cell(o) for c in columns], "href": row_link(o) if row_link else None} for o in page.object_list]
    return render(request, "owner/list.html", {
        "title": title, "columns": columns, "rows": rows, "page": page, "filters": filters, "date_field": date_field,
        "q": q, "has_search": bool(search), "total": page.paginator.count, "intro": intro, "actions": actions or [],
    })


def _plain(v):
    return str(v).replace("\n", " ")
