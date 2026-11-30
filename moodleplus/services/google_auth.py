"""Checking a Google ID token on the server."""
from ..errors import Forbidden


class GoogleTokenVerifier:
    """Checks the ID token the Google sign-in button gives the browser."""

    def __init__(self, client_id: str):
        self.client_id = client_id

    def verify(self, credential: str) -> dict:
        """Return {email, name} if the token is valid. Otherwise raise Forbidden."""
        from google.auth.transport import requests as google_requests
        from google.oauth2 import id_token

        if not self.client_id:
            raise Forbidden("התחברות עם Google לא הוגדרה בשרת")
        from google.auth import exceptions

        # verify_oauth2_token checks the signature against Google's keys, that aud is our Client ID,
        # that the token hasn't expired, and that accounts.google.com issued it
        try:
            info = id_token.verify_oauth2_token(credential, google_requests.Request(), self.client_id)
        except exceptions.TransportError:
            raise Forbidden("לא הצלחנו לבדוק את ההתחברות מול Google. נסה שוב בעוד רגע")
        except (ValueError, exceptions.GoogleAuthError):
            raise Forbidden("ההתחברות עם Google נכשלה. נסה שוב")
        if not info.get("email_verified"):
            raise Forbidden("כתובת המייל בחשבון Google לא מאומתת")
        return {"email": info["email"].lower(), "name": info.get("name", "")}
