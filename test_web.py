import unittest
import test_core


class HomePage(unittest.TestCase):
    setUp = test_core.TestCore.setUp

    def test_shell_without_access_to_private_data(self):
        self.c.headers.pop("authorization")
        for path in ("/home/", "/home/home.js", "/home/style.css"):
            page = self.c.get(path)
            self.assertEqual(page.status_code, 200)
            self.assertNotIn("a"*40, page.text)
            self.assertNotIn(self.f, page.text)
        self.assertEqual(self.c.get("/home/%2e%2e/app.py").status_code, 404)
        for path in ("/residents", "/routes", "/household/budget",
                     f"/residents/{self.f}/timeline"):
            self.assertEqual(self.c.get(path).status_code, 401)
