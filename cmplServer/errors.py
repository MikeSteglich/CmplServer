class ServerException(Exception):
    """ error of the configuration or the start of the server """


class RequestException(Exception):
    """ a request is rejected - the message is sent to the client together with the HTTP status """

    def __init__(self, message, httpStatus=422):
        super().__init__(message)
        self.httpStatus = httpStatus
