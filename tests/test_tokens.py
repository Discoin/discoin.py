from unittest import TestCase, main

from fake_api import TEST_TOKEN, TOKEN

from discoin import DiscoinClient

TEST_TOKEN_WARNING = (
    "This client uses a Discoin test token. "
    "Its transactions are simulated and no coins move."
)


class TokenTests(TestCase):
    def test_23_only_a_test_token_logs_the_warning(self):
        with self.assertLogs("discoin", "WARNING") as logs:
            DiscoinClient(TEST_TOKEN)

        self.assertEqual(
            [record.getMessage() for record in logs.records], [TEST_TOKEN_WARNING]
        )

        with self.assertNoLogs("discoin"):
            DiscoinClient(TOKEN)

    def test_24_bad_arguments_are_refused_without_showing_the_token(self):
        for token in ("", "secret-token\n", "secret token", "secret-tokén"):
            with self.subTest(token), self.assertRaises(ValueError) as caught:
                DiscoinClient(token)

            self.assertNotIn("secret", str(caught.exception))

    def test_24_options_out_of_range_are_refused(self):
        for options in (
            {"base_url": "discoin.dev/api"},
            {"base_url": "ftp://discoin.dev"},
            {"base_url": "https://"},
            {"timeout_seconds": 0},
            {"timeout_seconds": -1},
            {"max_retries": -1},
        ):
            with self.subTest(options), self.assertRaises(ValueError):
                DiscoinClient(TOKEN, **options)


if __name__ == "__main__":
    main()
