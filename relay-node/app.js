"use strict";

// Point d'entrée cPanel / o2switch ("Application startup file" = app.js).
// Passenger fournit process.env.PORT ; en local : node app.js --port 8787
const { run } = require("./src/main");

run(process.argv.slice(2)).then(
  (code) => {
    if (typeof code === "number") {
      process.exitCode = code;
    }
  },
  (err) => {
    console.error(err && err.stack ? err.stack : err);
    process.exitCode = 1;
  }
);
