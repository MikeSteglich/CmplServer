class ServerException(Exception):
    """ error of the configuration or the start of the server """


class RequestException(Exception):
    """ a request is rejected - the message is sent to the client together with the HTTP status

        reason   optional, for clients that show a message of their own """

    def __init__(self, message, httpStatus=422, reason=None):
        super().__init__(message)
        self.httpStatus = httpStatus
        self.reason = reason
