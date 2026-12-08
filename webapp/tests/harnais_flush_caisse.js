// Harnais de test_caisse_pc_js.py : évalue `flushOfflineQueue` de caisse.js dans un bac à sable
// Node, avec un faux navigateur, et imprime le verdict de trois scénarios en JSON.
// Usage : node harnais_flush_caisse.js <chemin de caisse.js>
// Un contrôle sur le texte du script ne tiendrait pas : ce qui compte est ce qui RESTE dans la
// file quand le PC n'a pas tout écrit.
'use strict';
const fs = require('fs');
const vm = require('vm');

const source = fs.readFileSync(process.argv[2], 'utf8');
const debut = source.search(/^(async )?function flushOfflineQueue\(/m);
if (debut < 0) throw new Error('fonction introuvable dans caisse.js : flushOfflineQueue');
const FLUSH = source.slice(debut, source.indexOf('\n}\n', debut) + 3);

function bac(reponse, file) {
  const magasin = {'pos-queue-7': JSON.stringify(file)};
  const journal = {rechargements: 0};
  const ctx = {
    console: {info() {}, warn() {}, error() {}},
    JSON, Promise, SESSION_ID: 7,
    setTimeout: (f) => { journal.rechargements += 1; },
    location: {reload() { journal.rechargements += 1; }},
    localStorage: {
      getItem: (k) => (k in magasin ? magasin[k] : null),
      setItem: (k, v) => { magasin[k] = v; },
      removeItem: (k) => { delete magasin[k]; },
    },
    fetch: async () => reponse,
  };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(FLUSH, ctx);
  return {ctx, magasin, journal};
}

const reste = (magasin) => {
  const brut = magasin['pos-queue-7'];
  return brut === undefined ? null : JSON.parse(brut).map((v) => v.offline_uuid);
};

async function jouer() {
  const file = [{offline_uuid: 'u-1'}, {offline_uuid: 'u-2'}];
  const verdict = {};

  // 1. le PC écrit tout : la file est vidée
  let b = bac({ok: true, status: 200, json: async () => ({results: [{offline_uuid: 'u-1'}, {offline_uuid: 'u-2'}], errors: [], count: 2})}, file);
  await b.ctx.flushOfflineQueue();
  verdict.tout_ecrit = reste(b.magasin);

  // 2. le PC n'écrit qu'une vente : l'autre RESTE en file
  b = bac({ok: true, status: 200, json: async () => ({results: [{offline_uuid: 'u-1'}], errors: [{offline_uuid: 'u-2', error: 'database is locked'}], count: 1})}, file);
  await b.ctx.flushOfflineQueue();
  verdict.une_seule_ecrite = reste(b.magasin);

  // 2b. le PC refuse une vente DÉFINITIVEMENT : elle quitte la file, pas de réessai sans fin
  b = bac({ok: true, status: 200, json: async () => ({results: [], errors: [{offline_uuid: 'u-1', error: 'total_ttc', definitif: true}, {offline_uuid: 'u-2', error: 'locked', definitif: false}], count: 0})}, file);
  await b.ctx.flushOfflineQueue();
  verdict.un_refus_definitif = reste(b.magasin);

  // 3. le PC refuse tout (409) : la file est intacte
  b = bac({ok: false, status: 409, json: async () => ({results: [], errors: [{error: 'x'}], count: 0})}, file);
  await b.ctx.flushOfflineQueue();
  verdict.refus_409 = reste(b.magasin);

  process.stdout.write(JSON.stringify(verdict));
}

jouer().catch((e) => { process.stderr.write(String(e && e.stack || e)); process.exit(1); });
