"use strict";

const path = require("path");
const { RelayApp } = require("./app");
const { RelayCore } = require("./store");
const { runSelfTest } = require("./selftest");
const { APP_VERSION, PROTO_VERSION } = require("./protocol");

const DEFAULT_DB = path.join(__dirname, "..", "data", "relay.json");

function usage() {
  return [
    `OllChat relay Node ${APP_VERSION} (protocole v${PROTO_VERSION}) — zéro dépendance npm`,
    "",
    "Usage : node app.js [options]",
    "",
    "  --host ADRESSE        adresse d'écoute (défaut : 127.0.0.1, ou OLLCHAT_HOST)",
    "  --port PORT           port d'écoute (défaut : OLLCHAT_PORT, PORT, puis 8787)",
    "  --db CHEMIN           fichier de données JSON (défaut : OLLCHAT_DB ou data/relay.json)",
    "  --self-test [FICHIER] lance le scénario complet contre un relais temporaire",
    "  --set-plan USER PLAN  change l'offre d'un compte (free|pro)",
    "  --stats               affiche les compteurs du relais",
    "  --version             affiche la version",
    "  --help                affiche cette aide",
    "",
    "Variables d'environnement : OLLCHAT_DB, OLLCHAT_HOST, OLLCHAT_PORT, PORT (Passenger), OLLCHAT_DEBUG.",
    "o2switch / cPanel : démarrer avec le fichier app.js, Passenger fournit PORT.",
  ].join("\n");
}

function parseArgs(argv) {
  const args = {
    host: null,
    port: null,
    db: null,
    selfTest: null,
    setPlan: null,
    stats: false,
    help: false,
    version: false,
  };
  const list = [...argv];
  const take = (i, flag) => {
    if (i + 1 >= list.length || list[i + 1].startsWith("--")) {
      throw new Error(`valeur manquante pour ${flag}`);
    }
    return list[i + 1];
  };
  for (let i = 0; i < list.length; i += 1) {
    const a = list[i];
    if (a === "--host") {
      args.host = take(i, a);
      i += 1;
    } else if (a === "--port") {
      args.port = take(i, a);
      i += 1;
    } else if (a === "--db") {
      args.db = take(i, a);
      i += 1;
    } else if (a === "--self-test") {
      if (i + 1 < list.length && !list[i + 1].startsWith("--")) {
        args.selfTest = list[i + 1];
        i += 1;
      } else {
        args.selfTest = "";
      }
    } else if (a === "--set-plan") {
      if (i + 2 >= list.length) {
        throw new Error("--set-plan attend USER PLAN");
      }
      args.setPlan = [list[i + 1], list[i + 2]];
      i += 2;
    } else if (a === "--stats") {
      args.stats = true;
    } else if (a === "--version") {
      args.version = true;
    } else if (a === "--help" || a === "-h") {
      args.help = true;
    } else {
      throw new Error(`option inconnue : ${a}`);
    }
  }
  return args;
}

function resolvePort(argPort) {
  if (argPort !== null) {
    return /^\d+$/.test(argPort) ? Number(argPort) : argPort;
  }
  if (process.env.OLLCHAT_PORT) {
    return Number(process.env.OLLCHAT_PORT);
  }
  if (process.env.PORT) {
    // Passenger may hand a numeric port or a socket path.
    return /^\d+$/.test(process.env.PORT) ? Number(process.env.PORT) : process.env.PORT;
  }
  return 8787;
}

function resolveHost(argHost, port) {
  if (argHost) {
    return argHost;
  }
  if (process.env.OLLCHAT_HOST) {
    return process.env.OLLCHAT_HOST;
  }
  if (typeof port === "number" && (process.env.PORT || process.env.OLLCHAT_PORT)) {
    return "0.0.0.0";
  }
  return "127.0.0.1";
}

function resolveDb(argDb) {
  return argDb || process.env.OLLCHAT_DB || DEFAULT_DB;
}

async function run(argv) {
  let args;
  try {
    args = parseArgs(argv);
  } catch (err) {
    console.error(`Erreur : ${err.message}`);
    console.error(usage());
    return 2;
  }
  if (args.help) {
    console.log(usage());
    return 0;
  }
  if (args.version) {
    console.log(`ollchat-relay-node ${APP_VERSION} (protocole v${PROTO_VERSION})`);
    return 0;
  }
  if (args.selfTest !== null) {
    return runSelfTest(args.selfTest || null);
  }

  const dbPath = resolveDb(args.db);
  const port = resolvePort(args.port);
  const host = resolveHost(args.host, port);

  if (args.setPlan) {
    const [user, plan] = args.setPlan;
    const core = new RelayCore(dbPath);
    try {
      const ok = core.setPlan(user, plan);
      console.log(`plan ${ok ? "mis a jour" : "utilisateur introuvable"}: ${user} -> ${plan}`);
      return ok ? 0 : 1;
    } finally {
      core.close();
    }
  }
  if (args.stats) {
    const core = new RelayCore(dbPath);
    try {
      console.log(JSON.stringify(core.stats(), null, 2));
    } finally {
      core.close();
    }
    return 0;
  }

  const core = new RelayCore(dbPath);
  const app = new RelayApp(core, { host, port });
  try {
    const addr = await app.listen(port, host);
    const where =
      typeof addr === "string"
        ? `socket ${addr}`
        : `ws://${host}:${app.port} (sante http://${host}:${app.port}/health)`;
    console.log(
      `OllChat relay Node ${APP_VERSION} (protocole v${PROTO_VERSION}) a l'ecoute sur ${where} (db: ${dbPath})`
    );
  } catch (err) {
    console.error(`Impossible de demarrer le relais : ${err && err.message ? err.message : err}`);
    core.close();
    return 1;
  }

  let stopping = false;
  const stop = async (signal) => {
    if (stopping) {
      return;
    }
    stopping = true;
    console.log(`arret du relais (${signal})`);
    try {
      await app.close();
    } catch {
      /* ignore */
    }
    core.close();
    process.exit(0);
  };
  process.on("SIGINT", () => stop("SIGINT"));
  process.on("SIGTERM", () => stop("SIGTERM"));
  return null;
}

module.exports = { run, parseArgs, resolvePort, resolveHost, resolveDb };
