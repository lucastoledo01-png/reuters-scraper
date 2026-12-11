import unittest

from youtube_coletor import chave_do_video


class ChaveDoVideo(unittest.TestCase):
    def test_cabe_na_regra_da_rota(self):
        import re
        for url in ["https://www.youtube.com/watch?v=wcYPbyVa88s", "https://youtu.be/A_b-123456", "https://www.youtube.com/shorts/XyZ12345678"]:
            self.assertRegex(chave_do_video(url), re.compile(r"^[a-z0-9-]{3,60}$"))

    def test_usa_o_id_do_video(self):
        self.assertEqual(chave_do_video("https://www.youtube.com/watch?v=wcYPbyVa88s&t=3"), "yt-wcypbyva88s")


if __name__ == "__main__":
    unittest.main()
