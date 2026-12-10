class InstaloaderException(Exception):
    """Base exception for this script.

    :note: This exception should not be raised directly."""


class QueryReturnedBadRequestException(InstaloaderException):
    pass


class QueryReturnedForbiddenException(InstaloaderException):
    pass


class ProfileNotExistsException(InstaloaderException):
    pass


class ProfileHasNoPicsException(InstaloaderException):
    """
    .. deprecated:: 4.2.2
       Not raised anymore.
    """


class PrivateProfileNotFollowedException(InstaloaderException):
    pass


class LoginRequiredException(InstaloaderException):
    pass


class LoginException(InstaloaderException):
    pass


class TwoFactorAuthRequiredException(LoginException):
    pass


class BrowserVerificationRequiredException(TwoFactorAuthRequiredException):
    pass


class InvalidArgumentException(InstaloaderException):
    pass


class BadResponseException(InstaloaderException):
    pass


class BadCredentialsException(LoginException):
    pass


class ConnectionException(InstaloaderException):
    pass


class PostChangedException(InstaloaderException):
    """.. versionadded:: 4.2.2"""


class QueryReturnedNotFoundException(ConnectionException):
    pass


class TooManyRequestsException(ConnectionException):
    pass

class IPhoneSupportDisabledException(InstaloaderException):
    pass

class AbortDownloadException(Exception):
    """
    Exception that is not catched in the error catchers inside the download loop and so aborts the
    download loop.

    This exception is not a subclass of ``InstaloaderException``.

    .. versionadded:: 4.7
    """


class RateLimited(AbortDownloadException):
    def __init__(self, url, retry_after=None, server_date=None, *, additional=()):
        super().__init__(f'HTTP 429 at {url}; stopping.')
        self.url = url
        self.notices = [(url, retry_after, server_date), *additional]
