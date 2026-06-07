from cryptography.fernet import Fernet, InvalidToken

_fernet: Fernet | None = None

def _get_fernet() -> Fernet:
    global _fernet
    if _fernet is None:
        from config import ENCRYPTION_KEY
        if not ENCRYPTION_KEY:
            raise RuntimeError(
                "ENCRYPTION_KEY is not set. "
                "Generate one with: python -c \"from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())\""
            )
        _fernet = Fernet(ENCRYPTION_KEY.encode())
    return _fernet

def encrypt_session(session_str: str) -> str:
    return _get_fernet().encrypt(session_str.encode()).decode()

def decrypt_session(value: str) -> str:
    try:
        return _get_fernet().decrypt(value.encode()).decode()
    except InvalidToken:
        return value
