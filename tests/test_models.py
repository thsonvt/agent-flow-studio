import io
import json
import os
import unittest
from unittest.mock import patch

from agent_flow_studio.models import PROJECT_MODELS, PUBLIC_MODELS, model_catalog, published_models


class ModelCatalogTests(unittest.TestCase):
    def test_public_index_groups_current_api_models(self):
        index = """## Flagship models
- [Example](/api/docs/models/example.md): General reasoning.
## Life sciences
- [Research](/api/docs/pricing#specialized-models): Research tools. Model ID: `research-id`.
## Open-weight models
- [Local](/api/docs/models/local.md): Local inference.
## Deprecated models
- [Old](/api/docs/models/old.md): Shut down.
"""
        self.assertEqual([m["id"] for m in published_models(index)], ["example", "research-id"])
        self.assertEqual([m["description"] for m in published_models(index)], ["General reasoning.", "Research tools."])
        with self.assertRaises(ValueError):
            published_models("<html>Unavailable</html>")

    def test_project_catalog_honors_shutdown_dates_and_scope(self):
        result = {"data": [{"id": "current"}, {"id": "retired", "shutdown_date": "2000-01-01"},
                           {"id": "future", "shutdown_date": "2999-01-01"}]}
        with patch.dict(os.environ, {"OPENAI_API_KEY": "example", "OPENAI_PROJECT_ID": "example-project"}), patch(
            "agent_flow_studio.models.urlopen", side_effect=[
                io.BytesIO(json.dumps(result).encode()),
                io.BytesIO(b"## Flagship models\n- [Current](/api/docs/models/current.md): Reasoning tasks."),
            ]
        ) as fetch:
            models = model_catalog()["models"]
            self.assertEqual([m["id"] for m in models], ["current", "future"])
            self.assertEqual([m["description"] for m in models], ["Reasoning tasks.", ""])
            docs_request = fetch.call_args_list[1].args[0]
            self.assertEqual(docs_request.full_url, PUBLIC_MODELS)
            self.assertFalse(docs_request.has_header("Authorization"))
            request = fetch.call_args_list[0].args[0]
            self.assertEqual(request.full_url, PROJECT_MODELS)
            self.assertEqual(request.get_header("Openai-project"), "example-project")
