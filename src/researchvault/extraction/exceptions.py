"""
These are different extraction exceptions, 
Why separate these?

The worker should not need to understand the underlying PDF library's exceptions. The extractor adapter translates known library errors into our application-level exceptions.

For example, a temporary resource exhaustion error can become RetryableExtractionError.

An error indicating that a page's content is irrecoverably malformed can become PermanentExtractionError.
"""


class ExtractionError(Exception):
    """Base class for known extraction failures."""


class RetryableExtractionError(ExtractionError):
    """
    An extraction failure that may succeed on a subsequent attempt.
    """


class PermanentExtractionError(ExtractionError):
    """
    An extraction failure that is not expected to succeed on retry.
    """
