"use strict";

const crypto = require("crypto");

// Shared constants and validators for the OllChat relay protocol (v1).
// Mirrors protocol.py so the Node.js relay is wire-compatible with OllChat clients.
const PROTO_VERSION = 1;
const APP_VERSION = "1.0.1";

const DEFAULT_RELAY_URL = "ws://127.0.0.1:8787";
const DEFAULT_RELAY_PORT = 8787;
const DEFAULT_HOST = "127.0.0.1";

const CHUNK_RAW = 256 * 1024;
const MAX_FRAME_BYTES = 4 * 1024 * 1024;
const MAX_TEXT_BYTES = 16 * 1024;
const MAX_CHUNKS = 16384;
const MAX_GROUPS_HARD = 1000;
const SESSION_TTL = 30 * 86400;
const RATE_CAPACITY = 180.0;
const RATE_REFILL = 30.0;
const CHUNK_RATE_CAPACITY = 120.0;
const CHUNK_RATE_REFILL = 25.0;

const CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
const CODE_PREFIX = "SWBS";

const USERNAME_RE = /^[a-z0-9_.-]{3,20}$/;
const USERNAME_MIN = 3;
const USERNAME_MAX = 20;
const PASSWORD_MIN = 8;
const PASSWORD_MAX = 128;

const MESSAGE_KINDS = ["dm", "group"];

const PLANS = {
  free: {
    label: "Gratuit",
    max_file: 25 * 1024 * 1024,
    max_storage: 100 * 1024 * 1024,
    max_groups: 3,
    max_group_members: 10,
    offline_days: 7,
    file_days: 7,
  },
  pro: {
    label: "Pro à vie",
    max_file: 2 * 1024 ** 3,
    max_storage: 10 * 1024 ** 3,
    max_groups: 999,
    max_group_members: 100,
    offline_days: 3650,
    file_days: 30,
  },
};

const ERROR_MESSAGES = {
  bad_request: "Requête invalide.",
  bad_version: "Version de protocole non prise en charge.",
  username_taken: "Ce nom d'utilisateur est déjà pris.",
  username_invalid: "Nom d'utilisateur invalide (3 à 20 caractères : a-z, 0-9, _ . -).",
  password_weak: "Mot de passe trop court (8 caractères minimum).",
  bad_credentials: "Nom d'utilisateur ou mot de passe incorrect.",
  banned: "Ce compte est suspendu.",
  unauthorized: "Session expirée, reconnecte-toi.",
  not_friend: "Cette personne n'est pas dans tes contacts.",
  code_not_found: "Aucun compte avec ce code ami.",
  already_friend: "Vous êtes déjà amis.",
  request_pending: "Une demande est déjà en attente.",
  self_request: "Impossible de s'ajouter soi-même.",
  request_not_found: "Demande introuvable.",
  group_not_found: "Groupe introuvable.",
  group_full: "Ce groupe est complet pour ton offre.",
  group_limit: "Limite de groupes atteinte pour ton offre.",
  group_members_invalid: "Membres invalides : ajoute uniquement des amis.",
  file_too_large: "Fichier trop volumineux pour ton offre.",
  storage_full: "Espace de stockage du relais plein pour ton offre.",
  file_not_found: "Fichier introuvable ou expiré.",
  file_forbidden: "Tu n'as pas accès à ce fichier.",
  rate_limited: "Trop de requêtes, ralentis un peu.",
  invalid_payload: "Charge utile chiffrée invalide.",
  server_error: "Erreur interne du relais.",
};

class ProtocolError extends Error {
  constructor(code, message = null) {
    const text = message || ERROR_MESSAGES[code] || code;
    super(text);
    this.name = "ProtocolError";
    this.code = code;
    this.message = text;
  }
}

function now() {
  return Date.now() / 1000;
}

function randomHex(bytes) {
  return crypto.randomBytes(bytes).toString("hex");
}

function makeFriendCode() {
  let body = "";
  for (let i = 0; i < 8; i += 1) {
    body += CODE_ALPHABET[crypto.randomInt(0, CODE_ALPHABET.length)];
  }
  return `${CODE_PREFIX}-${body.slice(0, 4)}-${body.slice(4)}`;
}

function charLength(value) {
  return Array.from(value).length;
}

function validUsername(name) {
  return typeof name === "string" && USERNAME_RE.test(name);
}

function validCode(code) {
  return (
    typeof code === "string" &&
    code.length === CODE_PREFIX.length + 10 &&
    code.startsWith(`${CODE_PREFIX}-`) &&
    code[9] === "-"
  );
}

function isHex(value, length) {
  if (typeof value !== "string" || value.length !== length) {
    return false;
  }
  return /^[0-9a-f]+$/.test(value);
}

function planLimits(plan) {
  return Object.prototype.hasOwnProperty.call(PLANS, plan) ? PLANS[plan] : PLANS.free;
}

function isPlainObject(value) {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

function b64e(data) {
  return Buffer.from(data).toString("base64");
}

// Equivalent of Python base64.b64decode(text, validate=True).
function b64dStrict(text) {
  if (typeof text !== "string") {
    throw new Error("invalid base64");
  }
  if (text.length % 4 !== 0 || !/^[A-Za-z0-9+/]*={0,2}$/.test(text)) {
    throw new Error("invalid base64");
  }
  return Buffer.from(text, "base64");
}

// Python int() equivalent for the integer fields accepted by the protocol.
function toInt(value) {
  if (typeof value === "number") {
    if (!Number.isFinite(value)) {
      return null;
    }
    return Math.trunc(value);
  }
  if (typeof value === "boolean") {
    return value ? 1 : 0;
  }
  if (typeof value === "string") {
    const s = value.trim();
    if (!/^[+-]?\d+$/.test(s)) {
      return null;
    }
    const n = Number(s);
    return Number.isFinite(n) ? Math.trunc(n) : null;
  }
  return null;
}

module.exports = {
  APP_VERSION,
  PROTO_VERSION,
  DEFAULT_RELAY_URL,
  DEFAULT_RELAY_PORT,
  DEFAULT_HOST,
  CHUNK_RAW,
  MAX_FRAME_BYTES,
  MAX_TEXT_BYTES,
  MAX_CHUNKS,
  MAX_GROUPS_HARD,
  SESSION_TTL,
  RATE_CAPACITY,
  RATE_REFILL,
  CHUNK_RATE_CAPACITY,
  CHUNK_RATE_REFILL,
  CODE_ALPHABET,
  CODE_PREFIX,
  USERNAME_RE,
  USERNAME_MIN,
  USERNAME_MAX,
  PASSWORD_MIN,
  PASSWORD_MAX,
  MESSAGE_KINDS,
  PLANS,
  ERROR_MESSAGES,
  ProtocolError,
  now,
  randomHex,
  makeFriendCode,
  charLength,
  validUsername,
  validCode,
  isHex,
  planLimits,
  isPlainObject,
  b64e,
  b64dStrict,
  toInt,
};
