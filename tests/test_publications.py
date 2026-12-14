import base64
import json
from unittest.mock import Mock, patch

import httpx

import test_post_list as fixtures
from app.api.v1.endpoints.publications import router
from app.core.config import settings
from app.db.models import Publication
from app.services.publishing import GitHubPublisher, PublicationError, get_publisher, render_mdx


class PublicationTest(fixtures.unittest.TestCase):
    def setUp(self):
        fixtures.PostListTest.setUp(self)
        self.db = self.client.app.dependency_overrides[fixtures.get_db]()
        self.user.role = "admin"
        self.client.app.include_router(router)
        self.publisher = Mock()
        self.publisher.prepare.return_value = "a" * 40
        self.publisher.dispatch.return_value = 123
        self.publisher.run.return_value = {"id": 123, "status": "completed", "conclusion": "success"}
        self.client.app.dependency_overrides[get_publisher] = lambda: self.publisher
        self.addCleanup(patch.stopall)
        patch.object(settings, "PUBLISH_GITHUB_TOKEN", "test-token").start()
        self.post = self.db.get(fixtures.Post, 1)
        self.post.title, self.post.content = "Test title", "# Test body"
        self.db.commit()

    def publish(self, post_id=1, slug="test-post"):
        return self.client.post(f"/posts/{post_id}/publish", json={"slug": slug})

    def test_only_successful_sync_publishes_and_is_idempotent(self):
        result = self.publish()
        self.assertEqual(result.status_code, 202, result.text)
        job_id = result.json()["id"]
        self.assertEqual(result.json()["status"], "running")
        self.assertFalse(self.post.is_published)
        self.assertEqual(self.publish().status_code, 409)
        self.publisher.run.return_value = {"id": 123, "status": "in_progress"}
        self.assertEqual(self.client.post(f"/publications/{job_id}/sync").json()["status"], "running")
        self.assertFalse(self.post.is_published)
        self.publisher.run.return_value = {"id": 123, "status": "completed", "conclusion": "success"}
        self.assertEqual(self.client.post(f"/publications/{job_id}/sync").json()["status"], "succeeded")
        self.assertTrue(self.post.is_published)
        self.assertEqual(self.post.published_slug, "test-post")
        self.assertEqual(self.post.published_snapshot["content"], "# Test body")
        self.client.post(f"/publications/{job_id}/sync")
        self.publisher.promote.assert_called_once_with("a" * 40)

    def test_failed_and_cancelled_runs_keep_drafts_private(self):
        for conclusion in ("failure", "cancelled", "timed_out"):
            self.publisher.run.return_value = {"id": 123, "status": "completed", "conclusion": conclusion}
            job_id = self.publish().json()["id"]
            result = self.client.post(f"/publications/{job_id}/sync")
            self.assertEqual(result.json()["status"], "failed")
            self.assertFalse(self.post.is_published)
        self.publisher.promote.assert_not_called()

    def test_republish_failure_keeps_existing_publication(self):
        self.post.is_published, self.post.published_slug = True, "test-post"
        self.post.published_snapshot = {"content": "Old deployed body"}
        self.db.commit()
        job_id = self.publish().json()["id"]
        self.publisher.run.return_value = {"id": 123, "status": "completed", "conclusion": "failure"}
        self.client.post(f"/publications/{job_id}/sync")
        self.assertTrue(self.post.is_published)
        self.assertEqual(self.post.published_snapshot["content"], "Old deployed body")

    def test_dispatch_uncertainty_and_promotion_conflict_block_retries(self):
        self.publisher.dispatch.side_effect = PublicationError("Dispatch uncertain")
        result = self.publish()
        self.assertEqual(result.json()["status"], "needs_attention")
        self.assertEqual(self.publish().status_code, 409)
        self.assertFalse(self.post.is_published)

    def test_content_promotion_failure_does_not_publish_in_db(self):
        job_id = self.publish().json()["id"]
        self.publisher.promote.side_effect = PublicationError("Main moved")
        result = self.client.post(f"/publications/{job_id}/sync")
        self.assertEqual(result.json()["status"], "needs_attention")
        self.assertFalse(self.post.is_published)
        self.assertEqual(self.publish().status_code, 409)

    def test_unrelated_run_and_transient_poll_failure_do_not_publish(self):
        job_id = self.publish().json()["id"]
        self.publisher.run.return_value = {"id": 999, "status": "completed", "conclusion": "success"}
        self.assertEqual(self.client.post(f"/publications/{job_id}/sync").status_code, 502)
        self.publisher.run.side_effect = PublicationError("Temporary outage")
        self.assertEqual(self.client.post(f"/publications/{job_id}/sync").status_code, 502)
        self.assertEqual(self.client.get(f"/publications/{job_id}").json()["status"], "running")
        self.assertFalse(self.post.is_published)
        self.publisher.promote.assert_not_called()

    def test_settings_permissions_and_validation(self):
        with patch.object(settings, "PUBLISH_GITHUB_TOKEN", ""):
            self.assertEqual(self.publish().status_code, 503)
        self.assertEqual(self.publish(4).status_code, 403)
        self.assertEqual(self.publish(999).status_code, 404)
        self.assertEqual(self.publish(slug="../unsafe").status_code, 422)
        self.publisher.prepare.assert_not_called()

    def test_writer_cannot_execute_mdx_build(self):
        self.user.role = "writer"
        self.db.commit()
        self.assertEqual(self.publish().status_code, 403)
        self.publisher.prepare.assert_not_called()

    def test_save_cannot_publish_or_change_inflight_content(self):
        self.assertEqual(self.client.put("/posts/1", json={"content": "x", "is_published": True}).status_code, 409)
        self.publish()
        self.assertEqual(self.client.put("/posts/1", json={"content": "x"}).status_code, 409)
        self.assertEqual(self.client.delete("/posts/1").status_code, 409)

    def test_public_responses_keep_deployed_snapshot_after_draft_save(self):
        job_id = self.publish().json()["id"]
        self.client.post(f"/publications/{job_id}/sync")
        self.assertEqual(self.client.put("/posts/1", json={"title": "Draft title", "content": "Draft body"}).status_code, 200)
        self.assertEqual(self.client.get("/posts/1").json()["content"], "Draft body")
        self.client.headers.pop("Authorization")
        public = self.client.get("/posts/1").json()
        self.assertEqual(public["title"], "Test title")
        self.assertEqual(public["content"], "# Test body")

    def test_status_checks_require_edit_permission(self):
        job_id = self.publish().json()["id"]
        other = fixtures.create_access_token({"sub": "other"})
        headers = {"Authorization": f"Bearer {other}"}
        self.assertEqual(self.client.get(f"/publications/{job_id}", headers=headers).status_code, 403)
        self.assertEqual(self.client.post(f"/publications/{job_id}/sync", headers=headers).status_code, 403)

    def test_global_slot_blocks_other_posts(self):
        self.publish()
        self.assertEqual(self.publish(2).status_code, 422)
        post = self.db.get(fixtures.Post, 2)
        post.title, post.content = "Another post", "Body"
        self.db.commit()
        self.assertEqual(self.publish(2, "another-post").status_code, 409)
        self.assertEqual(self.db.query(Publication).count(), 1)


class GitHubPublisherTest(fixtures.unittest.TestCase):
    def make_publisher(self, handler):
        client = httpx.Client(base_url="https://api.github.com", transport=httpx.MockTransport(handler))
        self.addCleanup(client.close)
        return GitHubPublisher(client)

    def test_candidate_commit_dispatch_and_nonforce_promotion(self):
        requests = []
        def handler(request):
            requests.append(request)
            if request.url.path.endswith("/git/ref/heads/main"):
                return httpx.Response(200, json={"object": {"sha": "base"}})
            if request.method == "GET":
                return httpx.Response(404)
            if request.url.path.endswith("/dispatches"):
                payload = json.loads(request.content)
                self.assertTrue(payload["return_run_details"])
                self.assertEqual(payload["inputs"], {"content_ref": "candidate"})
                return httpx.Response(200, json={"workflow_run_id": 123})
            if request.method == "PUT":
                payload = json.loads(request.content)
                text = base64.b64decode(payload["content"]).decode()
                self.assertIn("postId: 3", text)
                self.assertEqual(payload["branch"], "abs-publish-job")
                return httpx.Response(201, json={"commit": {"sha": "candidate"}})
            return httpx.Response(200, json={})
        publisher = self.make_publisher(handler)
        snapshot = {"id": 3, "title": "Title", "description": None, "date": "2026-01-01",
                    "tags": [], "authors": ["writer"], "image": None, "content": "# Body"}
        self.assertEqual(publisher.prepare("job", "test-post", snapshot), "candidate")
        self.assertEqual(publisher.dispatch("candidate"), 123)
        publisher.promote("candidate")
        self.assertFalse(json.loads(requests[-1].content)["force"])

    def test_existing_slug_cannot_overwrite_different_post(self):
        def handler(request):
            if request.url.path.endswith("/git/ref/heads/main"):
                return httpx.Response(200, json={"object": {"sha": "base"}})
            if request.method == "GET":
                return httpx.Response(200, json={"sha": "file", "content": base64.b64encode(b"---\npostId: 99\n---\n").decode()})
            return httpx.Response(201, json={})
        publisher = self.make_publisher(handler)
        with self.assertRaisesRegex(PublicationError, "다른 글"):
            publisher.prepare("job", "test-post", {"id": 3, "title": "T", "description": "", "date": "2026-01-01", "tags": [], "authors": [], "image": None, "content": "B"})

    def test_frontmatter_escapes_user_input(self):
        snapshot = {"id": 3, "title": 'Title\n---\npostId: 99', "description": "",
                    "date": "2026-01-01", "tags": [], "authors": [], "image": "", "content": "# Body"}
        text = render_mdx(snapshot)
        self.assertEqual(text.count("\n---\n"), 1)
        self.assertIn('title: "Title\\n---\\npostId: 99"', text)

    def test_github_errors_do_not_expose_response_body(self):
        publisher = self.make_publisher(lambda request: httpx.Response(403, json={"message": "private-debug-detail"}))
        with self.assertRaises(PublicationError) as error:
            publisher.run(123)
        self.assertNotIn("private-debug-detail", str(error.exception))
