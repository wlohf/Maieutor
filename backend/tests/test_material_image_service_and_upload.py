"""Regression coverage for owned image discovery, upload MIME and safe crops."""
import io
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image

from app.services import material_image_service as images
from app.utils.file_extract import _XhtmlToMarkdown, extract_pdf_embedded_images
from tests import test_material_archive_and_file as archive_tests


def png(width=100, height=80):
    output = io.BytesIO()
    Image.new("RGB", (width, height), "red").save(output, "PNG")
    return output.getvalue()


class ImageHelpersTests(unittest.TestCase):
    def test_normalization_and_links(self):
        self.assertEqual(images.normalize_asset_rel_path("./a/b/../c%20d.png?raw=1#x"), "a/c d.png")
        for bad in ("../secret.png", "a/../../secret.png", "C:/x.png", "a%00.png", "a.exe"):
            self.assertIsNone(images.normalize_asset_rel_path(bad))
        text = '![plot](<../foo/a b.png> "title")\n![[img/p.png|图]]\n```md\n![no](x.png)\n```\n![web](https://x/a.png)'
        refs = images.extract_markdown_image_refs(text)
        self.assertEqual(len(refs), 3)
        rewritten = images.rewrite_material_image_links(7, text)
        self.assertIn("/api/materials/7/assets/foo/a%20b.png", rewritten)
        self.assertIn("![图](/api/materials/7/assets/img/p.png)", rewritten)
        self.assertIn("![no](x.png)", rewritten)
        self.assertIn("![web](https://x/a.png)", rewritten)

    def test_html_images_preserved_and_active_content_skipped(self):
        parser = _XhtmlToMarkdown()
        parser.feed('<script><img src="bad.png"></script><svg><img src="bad2.png"></svg>'
                    '<img src="fig/a b.png" alt="图"><img src="javascript:alert(1)">')
        self.assertIn("![图](fig/a%20b.png)", parser.render())
        self.assertNotIn("bad", parser.render())
        self.assertNotIn("javascript", parser.render())

    def test_pdf_images_dedup_small_corrupt_and_page_metadata(self):
        import tempfile
        raw = png(100, 100)
        pages = [SimpleNamespace(images=[SimpleNamespace(data=raw), SimpleNamespace(data=png(10, 10)),
                                        SimpleNamespace(data=b"broken")]),
                 SimpleNamespace(images=[SimpleNamespace(data=raw), SimpleNamespace(data=png(120, 90))])]
        with tempfile.TemporaryDirectory() as directory:
            with patch("pypdf.PdfReader", return_value=SimpleNamespace(pages=pages)):
                found = extract_pdf_embedded_images(Path("fake.pdf"), Path(directory))
            self.assertEqual(len(found), 2)
            self.assertEqual([item["page"] for item in found], [1, 2])
            self.assertTrue((Path(directory) / found[0]["rel_path"]).is_file())


class MaterialImageEndpointsTests(archive_tests.MaterialArchiveAndFileTests):
    async def test_pdf_images_are_added_before_retrieval_projection(self):
        pdf = io.BytesIO()
        Image.new("RGB", (140, 100), "blue").save(pdf, "PDF")
        # This case exercises native-text upload ordering; scan detection has
        # separate coverage. The PIL-only PDF fixture itself has no text layer.
        with (
            patch("app.services.material_service.extract_pdf_toc_fast_isolated",
                  return_value={"page_count": 2, "entries": [], "is_scanned": False}),
            patch("app.services.material_service.extract_text_isolated",
                  return_value="[第 1 页]\nA diagram explained here.\n[第 2 页]\nOther text"),
        ):
            response = await self.client.post("/api/materials/upload",
                files={"file": ("book.pdf", pdf.getvalue(), "application/pdf")},
                data={"title": "Book", "sync_to_rag": "false"})
        self.assertEqual(response.status_code, 200, response.text)
        material_id = response.json()["id"]
        content = response.json()["content"]
        self.assertIn("![第 1 页插图 1](pdf_images/p1_img1.jpg)", content)
        self.assertLess(content.index("![第 1 页插图"), content.index("[第 2 页]"))
        listed = await self.client.get(f"/api/materials/{material_id}/images")
        self.assertEqual(listed.json()["images"][0]["source"], "pdf_image")

    async def test_fallback_images_and_symlinks_stay_owner_scoped(self):
        image_response = await self.client.post("/api/materials/upload",
            files={"file": ("fallback.png", png(), "image/png")},
            data={"title": "course / fallback.png", "sync_to_rag": "false"})
        self.assertEqual(image_response.status_code, 200, image_response.text)
        created = await self.client.post("/api/materials/create",
            json={"title": "course / notes.md", "content": "![fallback](fallback.png)"})
        material_id = created.json()["id"]
        async with self.factory() as db:
            listed = await images.list_material_images(db, user_id=1, material_id=material_id)
            self.assertEqual(listed[0]["source"], "fallback_material")
            self.assertIsNone(await images.resolve_material_image_path(
                db, user_id=2, material_id=material_id, asset_path="fallback.png"))
            base = self.data_dir / "uploads/material_assets" / str(material_id)
            base.mkdir(parents=True)
            secret = Path(self.temp.name) / "secret.png"
            secret.write_bytes(png())
            (base / "escape.png").symlink_to(secret)
            self.assertIsNone(await images.resolve_material_image_path(
                db, user_id=1, material_id=material_id, asset_path="escape.png"))

    async def test_mismatched_extension_upload_discover_crop_and_owner_scope(self):
        response = await self.client.post(
            "/api/materials/upload",
            files={"file": ("figure.jpg", png(), "image/jpeg")},
            data={"title": "Figure.jpg", "sync_to_rag": "false"})
        self.assertEqual(response.status_code, 200, response.text)
        material_id = response.json()["id"]
        response = await self.client.get(f"/api/materials/{material_id}/file")
        self.assertEqual(response.headers["content-type"], "image/png")
        listed = await self.client.get(f"/api/materials/{material_id}/images")
        self.assertEqual(listed.json()["images"][0]["width"], 100)
        async with self.factory() as db:
            result = await images.load_material_image_for_vision(db, user_id=1, material_id=material_id, max_edge=50)
            self.assertEqual((result["width"], result["rendered_width"]), (100, 50))
            self.assertTrue(result["data_url"].startswith("data:image/png;base64,"))
            self.assertEqual(len(await images.search_material_images(db, user_id=1, query="figure")), 1)
        response = await self.client.get(f"/api/materials/{material_id}/image-crop?x=.5&y=.5&w=1&h=1")
        self.assertEqual(response.status_code, 200, response.text)
        with Image.open(io.BytesIO(response.content)) as cropped:
            self.assertEqual(cropped.size, (50, 40))
        for bbox in ("x=0&y=0&w=0&h=1", "x=nan&y=0&w=1&h=1", "x=-1&y=0&w=1&h=1"):
            response = await self.client.get(f"/api/materials/{material_id}/image-crop?{bbox}")
            self.assertEqual(response.status_code, 400)
        self.uid = 2
        for endpoint in ("images", "image-crop?x=0&y=0&w=1&h=1"):
            self.assertEqual((await self.client.get(f"/api/materials/{material_id}/{endpoint}")).status_code, 404)

    async def test_companion_validation_normalization_and_magic_media(self):
        created = await self.client.post("/api/materials/create", json={"title": "notes", "content": "![图](a/p.jpg)"})
        material_id = created.json()["id"]
        response = await self.client.post(
            f"/api/materials/{material_id}/assets",
            data={"relative_path": "a/b/../p.jpg"}, files={"file": ("p.jpg", png(), "image/jpeg")})
        self.assertEqual(response.status_code, 200, response.text)
        response = await self.client.get(f"/api/materials/{material_id}/assets/a/p.jpg")
        self.assertEqual(response.headers["content-type"], "image/png")
        for data in (b"\x89PNG\r\n\x1a\n", png()[:50], b"not an image"):
            response = await self.client.post(f"/api/materials/{material_id}/assets",
                data={"relative_path": "p.png"}, files={"file": ("p.png", data, "image/png")})
            self.assertEqual(response.status_code, 400, response.text)
        listed = await self.client.get(f"/api/materials/{material_id}/images")
        self.assertEqual(len(listed.json()["images"]), 1)
        self.assertEqual(listed.json()["images"][0]["source"], "markdown_asset")

    async def test_archive_selective_assets_unmatched_standalone_and_base_folder(self):
        entries = [(f"notes/doc{i}.md", f"# Doc {i}\n![fig](p.png)".encode() if i == 0 else f"# Other {i}".encode())
                   for i in range(7)]
        entries += [("notes/p.png", png()), ("elsewhere/orphan.png", png(90, 90))]
        response = await self.client.post("/api/materials/upload-archive",
            files={"file": ("notes.zip", archive_tests._make_zip(entries), "application/zip")},
            data={"sync_to_rag": "false", "base_folder": " Course / ./ ../ Unit / "})
        self.assertEqual(response.status_code, 200, response.text)
        uploaded = response.json()["uploaded"]
        self.assertEqual(len(uploaded), 8)
        self.assertTrue(all(m["title"].startswith("Course / Unit / ") for m in uploaded))
        doc0 = next(m for m in uploaded if m["title"].endswith("doc0.md"))
        doc1 = next(m for m in uploaded if m["title"].endswith("doc1.md"))
        self.assertEqual((await self.client.get(f'/api/materials/{doc0["id"]}/assets/p.png')).status_code, 200)
        self.assertFalse((self.data_dir / "uploads/material_assets" / str(doc1["id"])).exists())

    async def test_companion_request_size_budget(self):
        from app.middleware.security import RequestSizeLimitMiddleware
        from app.config import settings
        called = []
        async def app(scope, receive, send):
            called.append(True)
        async def receive():
            return {"type": "http.request", "body": b"", "more_body": False}
        sent = []
        async def send(message):
            sent.append(message)
        with patch.object(settings, "MAX_REQUEST_BODY_MB", 20), patch.object(settings, "IMAGE_UPLOAD_MAX_MB", 40):
            await RequestSizeLimitMiddleware(app)(
                {"type": "http", "method": "POST", "path": "/api/materials/123/assets", "scheme": "http",
                 "server": ("test", 80), "query_string": b"",
                 "headers": [(b"content-length", str(25*1024*1024).encode())]},
                receive, send)
        self.assertTrue(called)
