import base64
import io
import json
import os
import unittest
from unittest.mock import patch

import httpx
from PIL import Image, PngImagePlugin

import store
import test_spending
import vision


class Vision(unittest.TestCase):
    cap = test_spending.Spending.cap
    view = test_spending.Spending.view

    def setUp(self):
        test_spending.Spending.setUp(self)
        self.enterContext(patch.dict(os.environ, VISION_PROVIDERS=json.dumps([
            dict(self.routes[0], id="eye", model="sight")])))
        out = io.BytesIO()
        info = PngImagePlugin.PngInfo()
        info.add_text("private", "hidden-location")
        Image.new("RGBA", (1400, 40)).save(out, "PNG", pnginfo=info)
        self.data = out.getvalue()
        self.url_image = self.path + "/vision/photo"

    def send(self, data=None, url=None):
        return self.c.post(url or self.url_image, content=self.data if data is None else data,
                           headers={"content-type":"image/png"})

    def test_private(self):
        self.cap(1000000)
        result = self.send()
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["description"], "收到")
        body = self.post.call_args.kwargs["json"]
        self.assertEqual(body["model"], "sight")
        self.assertNotIn("tools",body)
        self.assertNotIn(self.f,json.dumps(body))
        url = body["messages"][1]["content"][1]["image_url"]["url"]
        raw = base64.b64decode(url.split(",")[1])
        self.assertNotIn(b"hidden-location",raw)
        with Image.open(io.BytesIO(raw)) as image:
            self.assertEqual(image.width,1280)
            self.assertEqual(image.format,"JPEG")
        self.assertEqual(self.send().status_code,409)
        self.assertEqual(self.post.call_count,1)
        self.assertEqual(self.view()["spent_microusd"],120)
        with store.db() as q:
            self.assertFalse(q("SELECT 1 FROM turn WHERE resident=?",self.f))
            self.assertFalse(q("SELECT 1 FROM memory WHERE resident=?",self.f))

    def test_disabled_invalid_and_budget(self):
        with patch.dict(os.environ,VISION_PROVIDERS="[]"):
            self.assertEqual(self.send().status_code,409)
        self.assertEqual(self.send(b"https://example.invalid").status_code,422)
        self.assertEqual(self.send(b"a"*(vision.LIMIT+1)).status_code,413)
        self.assertEqual(self.send().status_code,409)
        self.cap(0)
        self.assertEqual(self.send().status_code,409)
        self.post.assert_not_called()

    def test_no_fallback(self):
        self.cap(1000000)
        self.post.return_value = httpx.Response(502)
        self.assertEqual(self.send().status_code,503)
        self.assertEqual(self.send().status_code,409)
        self.post.assert_called_once()

    def test_final_check_and_retry(self):
        self.cap(1000000)
        with patch("spending.permits_dispatch",return_value=False):
            self.assertEqual(self.send().status_code,409)
        self.post.assert_not_called()
        self.assertEqual(self.view()["held_microusd"],0)
        self.assertEqual(self.send().status_code,200)
        self.post.assert_called_once()
