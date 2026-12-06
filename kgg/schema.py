from drf_spectacular.openapi import AutoSchema


class KggAutoSchema(AutoSchema):
    """OpenAPI schema generation that also documents a request body for DELETE.

    drf-spectacular leaves out DELETE bodies (HTTP gives them no defined meaning),
    but DELETE /triples takes the triples to delete in the body.
    """

    def _get_request_body(self, direction="request"):
        if self.method != "DELETE":
            return super()._get_request_body(direction)
        # shortcut: build the body as for POST, the only check that differs is the method
        self.method = "POST"
        try:
            return super()._get_request_body(direction)
        finally:
            self.method = "DELETE"
