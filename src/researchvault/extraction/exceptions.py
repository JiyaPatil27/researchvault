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


# ---------------------------------------------------------------------------
# Lifecycle errors
#
# These describe the state of an extraction *job* (generations, run ownership,
# finalization), not the failure of a page. They deliberately do not derive
# from ExtractionError, which the worker treats as a page-level failure.
# ---------------------------------------------------------------------------

class ExtractionLifecycleError(Exception):
    """Base class for extraction job lifecycle violations."""


class ExtractionJobNotFoundError(ExtractionLifecycleError):
    """The extraction job does not exist."""


class ExtractionFinalizedError(ExtractionLifecycleError):
    """The extraction generation is finalized and can no longer be changed."""


class ExtractionNotFinalizableError(ExtractionLifecycleError):
    """The generation's pages are not in a state that allows finalization."""


class UnfinishedGenerationError(ExtractionLifecycleError):
    """An unfinished generation of this extraction identity already exists."""


class ExtractionAlreadyRunningError(ExtractionLifecycleError):
    """Another run currently owns this extraction generation."""


class StaleRunError(ExtractionLifecycleError):
    """
    The run no longer owns the extraction job.

    Raised when a run whose claim expired (and was taken over by another run)
    tries to persist job or page state.
    """
