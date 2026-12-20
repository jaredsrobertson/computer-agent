"""web_search: DuckDuckGo through the ddgs package (optional dependency).

The query goes to a search service, not to a destination the model picks, so
it is not counted as outbound. The results are outside content."""

from __future__ import annotations

import importlib.util

from ..registry import STRING, Turn, tool


def _available(cfg: dict) -> bool:
    return bool(cfg["web"].get("search")) and importlib.util.find_spec("ddgs") is not None


@tool("web_search", "Search the web for current facts you do not know (news, versions, prices, docs). Returns "
      "titles, links and snippets.", {"query": STRING}, ("query",), when=_available,
      hint="web_search for current facts you do not know; say where an answer came from.")
def web_search(turn: Turn, query: str) -> str:
    from ddgs import DDGS
    results = DDGS().text(query.strip(), max_results=int(turn.cfg["web"].get("search_results", 5)))
    return "\n\n".join(f"{r.get('title', '')}\n{r.get('href', '')}\n{r.get('body', '')}" for r in results) \
        or "no results"
