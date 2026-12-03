// Harnais de test_caisse_js.py : évalue deux sections de mobile.js dans un bac à sable Node,
// avec un faux navigateur, joue les scénarios, et imprime leur verdict en JSON.
// Usage : node harnais_caisse.js <chemin de mobile.js>
'use strict';
const fs = require('fs');
const vm = require('vm');

const source = fs.readFileSync(process.argv[2], 'utf8');
function section(debut, fin) {
  const i = source.indexOf(debut);
  const j = source.indexOf(fin, i);
  if (i < 0 || j < 0) throw new Error(`section introuvable dans mobile.js : ${debut}`);
  return source.slice(i, j);
}
const ETAT_PC = section('// ============ PC SelfFarm connection check ============', '// Polling auto toutes les 10s');
const APPAIRAGE = section('// ============ Appairage du coffre de sauvegarde ============', '(async function init()');

const b64u = (n, v) => Buffer.alloc(n, v).toString('base64url');
const tic = () => new Promise(ok => setImmediate(ok));

// `reponses` : ce que rend /api/pos/pair/cle, appel après appel — 'jette' pour un raté
// réseau ; au-delà de la liste, la dernière se répète.
function bac(reponses) {
  const journal = {fetch: [], toasts: [], put: [], ecouteurs: {}, boutons: {}};
  const store = {appairage: {key: 'appairage', value: {appareil: 'a1', secret: 's'.repeat(43), masque: b64u(32, 7)}}};
  let n = 0;
  const ctx = {
    console, Buffer, atob, btoa, crypto: globalThis.crypto, AbortController, Promise, TypeError,
    setTimeout: (f) => setImmediate(f), setInterval: () => 0,
    location: {hash: '', pathname: '/pos/mobile', origin: 'http://pc.invalid:8003'},
    history: {replaceState() {}},
    navigator: {userAgent: 'Android', onLine: true},
    document: {
      visibilityState: 'visible',
      addEventListener: (type, fn) => { (journal.ecouteurs[type] ||= []).push(fn); },
      getElementById: (id) => ({id, style: {}, textContent: '',
                                addEventListener: (type, fn) => { journal.boutons[id] = fn; }}),
    },
    app: {pcUrl: 'http://pc.invalid:8003'},
    toast: (message) => journal.toasts.push(message),
    dbGet: async (_, k) => store[k],
    dbPut: async (_, v) => { journal.put.push(v.key); store[v.key] = v; },
    dbDelete: async (_, k) => { delete store[k]; },
    syncBackup: () => {},
    fetch: async (url) => {
      journal.fetch.push(url);
      if (url.endsWith('/api/pos/pair/recue')) return {ok: true, status: 200};
      if (url.endsWith('/api/pos/health')) throw new TypeError('NetworkError');
      const r = reponses[Math.min(n++, reponses.length - 1)];
      if (r === 'jette') throw new TypeError('NetworkError');
      return {ok: r === 200, status: r, json: async () => ({coffre_masque: b64u(32, 9), coffre_id: 'c1'})};
    },
  };
  vm.createContext(ctx);
  vm.runInContext(ETAT_PC + '\n' + APPAIRAGE, ctx);
  return {ctx, journal};
}
const cles = (j) => j.fetch.filter(u => u.endsWith('/api/pos/pair/cle')).length;

async function main() {
  const v = {};
  {
    const {ctx, journal} = bac(['jette', 'jette', 202, 'jette', 200]);
    await vm.runInContext('reprendreAppairage()', ctx);
    v.rate = {cles: cles(journal), coffre: journal.put.includes('vault'),
              recue: journal.fetch.some(u => u.endsWith('/recue'))};
  }
  {
    const {ctx, journal} = bac(['jette', 'jette', 'jette', 'jette', 200]);
    await vm.runInContext('reprendreAppairage()', ctx);
    v.trois = {avis: journal.toasts.filter(m => m.includes('PC injoignable')).length,
               coffre: journal.put.includes('vault')};
  }
  {
    const {ctx, journal} = bac([202, 202, 200]);
    await vm.runInContext('Promise.all([reprendreAppairage(), reprendreAppairage()])', ctx);
    v.unique = {cles: cles(journal), coffres: journal.put.filter(k => k === 'vault').length};
  }
  {
    const {ctx, journal} = bac([200]);
    const ecouteurs = journal.ecouteurs.visibilitychange || [];
    ecouteurs.forEach(f => f());
    for (let k = 0; k < 20; k++) await tic();
    v.retour = {ecouteurs: ecouteurs.length, coffre: journal.put.includes('vault')};
  }
  {
    const {ctx, journal} = bac([202]);
    await vm.runInContext('reprendreAppairage()', ctx);
    v.epuisee = {cles: cles(journal), dernier: journal.toasts[journal.toasts.length - 1] || ''};
  }
  {
    const {ctx, journal} = bac([202]);
    await vm.runInContext('checkPCConnection()', ctx);
    await vm.runInContext('checkPCConnection()', ctx);
    const d_elle_meme = journal.toasts.slice();
    if (journal.boutons.pcStatusBtn) journal.boutons.pcStatusBtn();
    for (let k = 0; k < 20; k++) await tic();
    v.aide = {d_elle_meme, au_bouton: journal.toasts.slice(d_elle_meme.length)};
  }
  console.log(JSON.stringify(v));
}
main().catch(e => { console.error(e && e.stack || e); process.exit(1); });
