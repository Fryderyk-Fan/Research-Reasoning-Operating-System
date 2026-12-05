"""External metadata sources: DOI / arXiv / OpenAlex / Zotero adapters (§6.1).

All adapters are real HTTP clients. Without credentials/network they raise
SourceUnavailableError with configuration guidance — never fabricated metadata.
Contract tests use recorded responses (tests/contracts).
"""
from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from typing import Any

import httpx

from domain.errors import SourceUnavailableError


@dataclass
class ResolvedMetadata:
    title: str
    authors: list[str] = field(default_factory=list)
    year: int | None = None
    venue: str | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    abstract: str = ""
    source: str = "unknown"
    raw: dict[str, Any] = field(default_factory=dict)


class DoiResolver:
    """doi.org content negotiation (CSL JSON)."""

    name = "doi"

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    async def resolve(self, doi: str) -> ResolvedMetadata:
        doi = doi.strip().removeprefix("https://doi.org/")
        url = f"https://doi.org/{doi}"
        headers = {"Accept": "application/vnd.citationstyles.csl+json"}
        try:
            if self._client:
                resp = await self._client.get(url, headers=headers, follow_redirects=True)
            else:
                async with httpx.AsyncClient(timeout=30) as client:
                    resp = await client.get(url, headers=headers, follow_redirects=True)
        except httpx.HTTPError as exc:
            raise SourceUnavailableError(f"DOI 解析网络错误: {exc}") from exc
        if resp.status_code != 200:
            raise SourceUnavailableError(
                f"DOI 解析失败: HTTP {resp.status_code}", details={"doi": doi}
            )
        data = resp.json()
        authors = [
            " ".join(filter(None, [a.get("given", ""), a.get("family", "")]))
            for a in data.get("author", [])
        ]
        year = None
        issued = data.get("issued", {}).get("date-parts", [[None]])
        if issued and issued[0]:
            year = issued[0][0]
        return ResolvedMetadata(
            title=data.get("title", ""), authors=authors, year=year,
            venue=data.get("container-title"), doi=doi,
            abstract=data.get("abstract", ""), source=self.name, raw=data,
        )


class ArxivResolver:
    name = "arxiv"
    API = "https://export.arxiv.org/api/query"

    def __init__(self, client: httpx.AsyncClient | None = None) -> None:
        self._client = client

    async def resolve(self, arxiv_id: str) -> ResolvedMetadata:
        arxiv_id = re.sub(r"^arxiv:", "", arxiv_id.strip(), flags=re.I)
        params = {"id_list": arxiv_id}
        try:
            if self._client:
                resp = await self._client.get(self.API, params=params)
            else:
                async with httpx.AsyncClient(timeout=30) as client:
                    resp = await client.get(self.API, params=params)
        except httpx.HTTPError as exc:
            raise SourceUnavailableError(f"arXiv 查询网络错误: {exc}") from exc
        if resp.status_code != 200:
            raise SourceUnavailableError(
                f"arXiv 查询失败: HTTP {resp.status_code}", details={"arxiv_id": arxiv_id}
            )
        ns = {"atom": "http://www.w3.org/2005/Atom", "arxiv": "http://arxiv.org/schemas/atom"}
        root = ET.fromstring(resp.text)
        entry = root.find("atom:entry", ns)
        if entry is None:
            raise SourceUnavailableError("arXiv 未找到该 ID", details={"arxiv_id": arxiv_id})
        title = (entry.findtext("atom:title", "", ns) or "").strip().replace("\n", " ")
        authors = [a.findtext("atom:name", "", ns) or "" for a in entry.findall("atom:author", ns)]
        published = entry.findtext("atom:published", "", ns) or ""
        year = int(published[:4]) if published[:4].isdigit() else None
        abstract = (entry.findtext("atom:summary", "", ns) or "").strip().replace("\n", " ")
        doi = entry.findtext("arxiv:doi", None, ns)
        return ResolvedMetadata(
            title=title, authors=authors, year=year, doi=doi,
            arxiv_id=arxiv_id, abstract=abstract, source=self.name,
            raw={"published": published},
        )


class OpenAlexClient:
    name = "openalex"
    API = "https://api.openalex.org"

    def __init__(self, client: httpx.AsyncClient | None = None,
                 contact_email: str | None = None) -> None:
        self._client = client
        self.contact_email = contact_email or os.environ.get("OPENALEX_CONTACT_EMAIL", "")

    async def search_works(self, query: str, *, limit: int = 10) -> list[ResolvedMetadata]:
        params: dict[str, Any] = {"search": query, "per-page": limit}
        if self.contact_email:
            params["mailto"] = self.contact_email
        try:
            if self._client:
                resp = await self._client.get(f"{self.API}/works", params=params)
            else:
                async with httpx.AsyncClient(timeout=30) as client:
                    resp = await client.get(f"{self.API}/works", params=params)
        except httpx.HTTPError as exc:
            raise SourceUnavailableError(f"OpenAlex 网络错误: {exc}") from exc
        if resp.status_code != 200:
            raise SourceUnavailableError(
                f"OpenAlex 查询失败: HTTP {resp.status_code}", details={"query": query}
            )
        out: list[ResolvedMetadata] = []
        for work in resp.json().get("results", []):
            authors = [a.get("author", {}).get("display_name", "")
                       for a in work.get("authorships", [])]
            doi = (work.get("doi") or "").removeprefix("https://doi.org/") or None
            abstract = _invert_abstract(work.get("abstract_inverted_index"))
            out.append(ResolvedMetadata(
                title=work.get("display_name", ""), authors=authors,
                year=work.get("publication_year"),
                venue=(work.get("primary_location") or {}).get("source", {}) or {},
                doi=doi, abstract=abstract, source=self.name,
                raw={"openalex_id": work.get("id")},
            ))
        for item in out:
            if isinstance(item.venue, dict):
                item.venue = item.venue.get("display_name")
        return out


def _invert_abstract(index: dict[str, list[int]] | None) -> str:
    if not index:
        return ""
    positions: dict[int, str] = {}
    for word, idxs in index.items():
        for i in idxs:
            positions[i] = word
    return " ".join(positions[i] for i in sorted(positions))


class ZoteroClient:
    """Zotero Web API v3 read adapter (user-authorized libraries only)."""

    name = "zotero"
    API = "https://api.zotero.org"

    def __init__(self, *, api_key: str | None = None, library_id: str | None = None,
                 library_type: str = "user",
                 client: httpx.AsyncClient | None = None) -> None:
        self.api_key = api_key if api_key is not None else os.environ.get("ZOTERO_API_KEY", "")
        self.library_id = library_id or os.environ.get("ZOTERO_LIBRARY_ID", "")
        self.library_type = library_type or os.environ.get("ZOTERO_LIBRARY_TYPE", "user")
        self._client = client
        if not self.api_key or not self.library_id:
            raise SourceUnavailableError(
                "Zotero 未配置（需要 ZOTERO_API_KEY 与 ZOTERO_LIBRARY_ID）",
                suggested_action="configure_zotero_credentials",
            )

    def _headers(self) -> dict[str, str]:
        return {"Zotero-API-Key": self.api_key, "Zotero-API-Version": "3"}

    async def _get(self, path: str, params: dict[str, Any] | None = None) -> httpx.Response:
        url = f"{self.API}/{self.library_type}s/{self.library_id}{path}"
        try:
            if self._client:
                return await self._client.get(url, headers=self._headers(), params=params)
            async with httpx.AsyncClient(timeout=30) as client:
                return await client.get(url, headers=self._headers(), params=params)
        except httpx.HTTPError as exc:
            raise SourceUnavailableError(f"Zotero 网络错误: {exc}") from exc

    async def list_items(self, *, since_version: int = 0, limit: int = 100) -> list[dict[str, Any]]:
        resp = await self._get("/items", params={
            "since": since_version, "limit": limit, "itemType": "-attachment",
        })
        if resp.status_code == 403:
            raise SourceUnavailableError("Zotero 授权失败：检查 API Key 与库权限")
        if resp.status_code != 200:
            raise SourceUnavailableError(f"Zotero 查询失败: HTTP {resp.status_code}")
        return resp.json()

    async def get_attachment_file(self, item_key: str) -> bytes:
        resp = await self._get(f"/items/{item_key}/file")
        if resp.status_code != 200:
            raise SourceUnavailableError(
                f"Zotero 附件下载失败: HTTP {resp.status_code}",
                details={"item_key": item_key},
            )
        return resp.content

    @staticmethod
    def to_metadata(item: dict[str, Any]) -> ResolvedMetadata:
        data = item.get("data", {})
        creators = data.get("creators", [])
        authors = [
            c.get("name") or " ".join(filter(None, [c.get("firstName"), c.get("lastName")]))
            for c in creators
        ]
        year = None
        date = data.get("date", "")
        m = re.search(r"(\d{4})", date)
        if m:
            year = int(m.group(1))
        return ResolvedMetadata(
            title=data.get("title", ""), authors=authors, year=year,
            venue=data.get("publicationTitle"), doi=data.get("DOI") or None,
            abstract=data.get("abstractNote", ""), source="zotero",
            raw={"key": item.get("key"), "version": item.get("version"),
                 "tags": [t.get("tag") for t in data.get("tags", [])]},
        )
