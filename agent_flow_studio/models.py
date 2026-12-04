"""Read the live OpenAI catalog without a model invocation or a client-side key."""

import json
import os
import re
from datetime import datetime, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen


PUBLIC_MODELS = "https://developers.openai.com/api/docs/models/all.md"
PROJECT_MODELS = "https://api.openai.com/v1/models"


def published_models(markdown):
    models = {}
    group = ""
    for line in markdown.splitlines():
        if line.startswith("## "):
            group = line[3:].strip()
        if not group or group.lower().startswith(("deprecated", "retired", "shut down", "open-weight")):
            continue
        if not line.startswith("- [") or re.search(r"\):\s*(?:Deprecated|Shut down|Retired)\b", line, re.I):
            continue
        match = re.search(r"Model ID:\s*`([^`]+)`", line) or re.search(r"\]\(/api/docs/models/([\w.-]+)\.md\)", line)
        if match:
            description = line.partition("):")[2].strip()
            description = re.sub(r"\s*Model ID:\s*`[^`]+`\.?", "", description).strip()
            description = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", description).replace("`", "")
            models.setdefault(match[1], {"id": match[1], "group": group, "description": description})
    if not models:
        raise ValueError("OpenAI's public catalog could not be read. Refresh the model list to retry.")
    return list(models.values())


def public_catalog():
    request = Request(PUBLIC_MODELS, headers={"User-Agent": "Agent-Flow-Studio/0.1"})
    with urlopen(request, timeout=8) as response:
        return published_models(response.read().decode("utf-8"))


def model_catalog():
    key = os.getenv("OPENAI_API_KEY")
    headers = {"User-Agent": "Agent-Flow-Studio/0.1"}
    if key:
        headers["Authorization"] = "Bearer " + key
        for var, header in (("OPENAI_PROJECT_ID", "OpenAI-Project"), ("OPENAI_ORG_ID", "OpenAI-Organization")):
            if os.getenv(var):
                headers[header] = os.environ[var]
    try:
        if not key:
            return {"source": "OpenAI public catalog", "models": public_catalog()}
        with urlopen(Request(PROJECT_MODELS, headers=headers), timeout=8) as response:
            data = json.load(response)["data"]
        today = datetime.now(timezone.utc).date().isoformat()
        models = {item["id"]: {"id": item["id"], "group": "", "description": item.get("description") or ""}
                  for item in data if item.get("id") and (not item.get("shutdown_date") or item["shutdown_date"] > today)}
        try:
            for public in public_catalog():
                entry = models.get(public["id"])
                if entry is not None:
                    entry["group"] = public["group"]
                    entry["description"] = entry["description"] or public["description"]
        except (OSError, ValueError):
            pass  # Project model IDs remain usable if the documentation site is unavailable.
        return {"source": "OpenAI project", "models": [models[name] for name in sorted(models)]}
    except HTTPError as exc:
        raise ValueError(f"OpenAI returned HTTP {exc.code}. Check project access and refresh the model list.") from exc
    except (URLError, OSError, UnicodeError, KeyError, TypeError, json.JSONDecodeError) as exc:
        raise ValueError("OpenAI's catalog is unavailable. Refresh the model list to retry.") from exc
