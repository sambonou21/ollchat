"""Shared constants and validators for the OllChat relay protocol (v1)."""
from __future__ import annotations

import re
import secrets

PROTO_VERSION = 1
APP_VERSION = "1.0.1"

DEFAULT_RELAY_URL = "ws://127.0.0.1:8787"
DEFAULT_RELAY_PORT = 8787
DEFAULT_HOST = "127.0.0.1"

CHUNK_RAW = 256 * 1024            # plaintext bytes per file chunk
MAX_FRAME_BYTES = 4 * 1024 * 1024  # websockets max_size on both ends
MAX_TEXT_BYTES = 16 * 1024
MAX_CHUNKS = 16384

CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
CODE_PREFIX = "SWBS"

USERNAME_RE = re.compile(r"^[a-z0-9_.-]{3,20}$")
USERNAME_MIN = 3
USERNAME_MAX = 20
PASSWORD_MIN = 8
PASSWORD_MAX = 128

MESSAGE_KINDS = ("dm", "group")

PLANS = {
    "free": {
        "label": "Gratuit",
        "max_file": 25 * 1024 * 1024,
        "max_storage": 100 * 1024 * 1024,
        "max_groups": 3,
        "max_group_members": 10,
        "offline_days": 7,
        "file_days": 7,
    },
    "pro": {
        "label": "Pro à vie",
        "max_file": 2 * 1024 ** 3,
        "max_storage": 10 * 1024 ** 3,
        "max_groups": 999,
        "max_group_members": 100,
        "offline_days": 3650,
        "file_days": 30,
    },
}

ERROR_MESSAGES = {
    "bad_request": "Requête invalide.",
    "bad_version": "Version de protocole non prise en charge.",
    "username_taken": "Ce nom d'utilisateur est déjà pris.",
    "username_invalid": "Nom d'utilisateur invalide (3 à 20 caractères : a-z, 0-9, _ . -).",
    "password_weak": "Mot de passe trop court (8 caractères minimum).",
    "bad_credentials": "Nom d'utilisateur ou mot de passe incorrect.",
    "banned": "Ce compte est suspendu.",
    "unauthorized": "Session expirée, reconnecte-toi.",
    "not_friend": "Cette personne n'est pas dans tes contacts.",
    "code_not_found": "Aucun compte avec ce code ami.",
    "already_friend": "Vous êtes déjà amis.",
    "request_pending": "Une demande est déjà en attente.",
    "self_request": "Impossible de s'ajouter soi-même.",
    "request_not_found": "Demande introuvable.",
    "group_not_found": "Groupe introuvable.",
    "group_full": "Ce groupe est complet pour ton offre.",
    "group_limit": "Limite de groupes atteinte pour ton offre.",
    "group_members_invalid": "Membres invalides : ajoute uniquement des amis.",
    "file_too_large": "Fichier trop volumineux pour ton offre.",
    "storage_full": "Espace de stockage du relais plein pour ton offre.",
    "file_not_found": "Fichier introuvable ou expiré.",
    "file_forbidden": "Tu n'as pas accès à ce fichier.",
    "rate_limited": "Trop de requêtes, ralentis un peu.",
    "invalid_payload": "Charge utile chiffrée invalide.",
    "server_error": "Erreur interne du relais.",
}


def make_friend_code(rng: secrets.SystemRandom | None = None) -> str:
    r = rng or secrets.SystemRandom()
    body = "".join(r.choice(CODE_ALPHABET) for _ in range(8))
    return f"{CODE_PREFIX}-{body[:4]}-{body[4:]}"


def valid_username(name: object) -> bool:
    return isinstance(name, str) and bool(USERNAME_RE.match(name))


def valid_code(code: object) -> bool:
    return (isinstance(code, str) and len(code) == len(CODE_PREFIX) + 10
            and code.startswith(CODE_PREFIX + "-") and code[9] == "-")


def plan_limits(plan: str) -> dict:
    return PLANS.get(plan, PLANS["free"])
