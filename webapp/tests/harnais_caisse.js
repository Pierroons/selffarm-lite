// Harnais de test_caisse_js.py : évalue deux sections de mobile.js dans un bac à sable Node,
// avec un faux navigateur, joue les scénarios, et imprime leur verdict en JSON.
// Usage : node harnais_caisse.js <chemin de mobile.js> [<entrée du contrat, en JSON>]
// Avec une entrée, il ne joue que le contrat entre les deux bouts : ce que la caisse lit du QR,
// ce qu'elle envoie, l'en-tête qu'elle fabrique, et le marché qu'elle dépose sans crypto.subtle.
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
const COFFRE = section('// ============ Coffre de sauvegarde (Lot D / E) ============',
                       '// ============ Appairage du coffre de sauvegarde ============');

function fonction(nom) {
  const debut = source.search(new RegExp(`^(async )?function ${nom}\\(`, 'm'));
  if (debut < 0) throw new Error(`fonction introuvable dans mobile.js : ${nom}`);
  return source.slice(debut, source.indexOf('\n}\n', debut) + 3);
}

const b64u = (n, v) => Buffer.alloc(n, v).toString('base64url');
const tic = () => new Promise(ok => setImmediate(ok));

// `reponses` : ce que rend /api/pos/pair/cle, appel après appel — 'jette' pour un raté
// réseau ; au-delà de la liste, la dernière se répète.
function bac(reponses, {coffre = false, appareil = 'a1'} = {}) {
  const journal = {fetch: [], toasts: [], put: [], ecouteurs: {}, boutons: {}, ecrans: []};
  const elements = {};
  const store = {appairage: {key: 'appairage', value: {appareil, secret: 's'.repeat(43), masque: b64u(32, 7)}}};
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
      getElementById: (id) => (elements[id] ||= {id, style: {}, textContent: '', innerHTML: '',
                                classList: {add() {}, remove() {}},
                                addEventListener: (type, fn) => { journal.boutons[id] = fn; }}),
    },
    app: {pcUrl: 'http://pc.invalid:8003', catalogue: [], visibility: {}},
    APP_VERSION: '0.0.0-essai',
    toast: (message) => journal.toasts.push(message),
    setScreen: (nom) => { journal.ecrans.push(nom); ctx.app.currentScreen = nom; },
    escapeHtml: (s) => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c])),
    dbGetAll: async () => [],
    dbGet: async (_, k) => store[k],
    dbPut: async (_, v) => { journal.put.push(v.key); store[v.key] = v; },
    dbDelete: async (_, k) => { delete store[k]; },
    syncBackup: () => {},
    fetch: async (url) => {
      journal.fetch.push(url);
      if (url.endsWith('/api/pos/pair/recue')) { journal.appairage_a_la_recue = 'appairage' in store; return {ok: true, status: 200}; }
      if (url.endsWith('/api/pos/health')) throw new TypeError('NetworkError');
      if (url.endsWith('/api/pos/version')) return {ok: true, status: 200, json: async () => ({version: '9.9.9-essai'})};
      if (url.includes('/api/pos/backup')) return {ok: false, status: 503, json: async () => ({})};
      if (url.endsWith('/api/pos/pair')) return {ok: true, status: 200, json: async () => ({appareil, en_attente: true})};
      const r = reponses[Math.min(n++, reponses.length - 1)];
      if (r === 'jette') throw new TypeError('NetworkError');
      return {ok: r === 200, status: r, json: async () => ({coffre_masque: b64u(32, 9), coffre_id: 'c1'})};
    },
  };
  vm.createContext(ctx);
  vm.runInContext(ETAT_PC + '\n' + (coffre ? COFFRE + '\n' : '') + APPAIRAGE, ctx);
  return {ctx, journal, elements};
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
  {
    const {ctx} = bac([202]);
    v.codes = Object.fromEntries(['3f2a91c04b7e4d2e9f1a', 'abcdef', 'abc', ''].map(
      id => [id, vm.runInContext(`codeDeVerification(${JSON.stringify(id)})`, ctx)]));
  }
  {
    const appareil = '3f2a91c04b7e4d2e9f1a0b2c3d4e5f60';
    const {ctx, journal, elements} = bac([202, 200], {coffre: true, appareil});
    ctx.location.hash = '#a=' + 'j'.repeat(32) + '.' + 'm'.repeat(43);
    await vm.runInContext('tryPairing()', ctx);
    for (let k = 0; k < 20; k++) await tic();     // l'écran se redessine sans être attendu
    v.presentation = {message: journal.toasts[0] || '', ecrans: journal.ecrans,
                      ecran_final: (elements.content || {}).innerHTML || ''};
  }
  {
    const {ctx, elements} = bac([202], {coffre: true, appareil: 'abcdef0123456789'});
    await vm.runInContext('renderCoffre()', ctx);
    const attente = elements.content.innerHTML;
    await vm.runInContext("dbPut('settings', {key: 'vault', value: {appareil: 'x'}})", ctx);
    await vm.runInContext("dbDelete('settings', 'appairage')", ctx);
    await vm.runInContext('renderCoffre()', ctx);
    v.ecran = {attente, apres: elements.content.innerHTML};
  }
  {
    const {ctx, elements} = bac([202], {coffre: true});
    vm.runInContext('renderStats = async () => {};', ctx);   // hors du sujet : la carte de connexion
    vm.runInContext('renderSettings()', ctx);
    v.reglages = (elements.content || {}).innerHTML || '';
  }
  {
    const {ctx, journal} = bac([202, 500, 500, 500, 200]);
    await vm.runInContext('reprendreAppairage()', ctx);
    v.erreur = {avis: journal.toasts.filter(m => m.includes('erreur (500)')).length,
                coffre: journal.put.includes('vault'), appairage_a_la_recue: journal.appairage_a_la_recue};
  }
  for (const code of [401, 410]) {
    const {ctx, journal} = bac([202, code]);
    await vm.runInContext('reprendreAppairage()', ctx);
    const reste = await ctx.dbGet('settings', 'appairage');
    v['refus' + code] = {efface: !reste, coffre: journal.put.includes('vault'),
                         dit: journal.toasts.some(m => m.includes('rescanne'))};
  }
  for (const appaire of [false, true]) {
    const {ctx, elements} = bac([202], {coffre: true});
    vm.runInContext("renderStats = async () => {}; APP_VERSION = '';", ctx);
    if (appaire) await vm.runInContext("dbPut('settings', {key: 'vault', value: {appareil: 'a1', secret: 's'.repeat(43)}})", ctx);
    vm.runInContext('renderSettings()', ctx);
    for (let k = 0; k < 20; k++) await tic();
    v[appaire ? 'version_appaire' : 'version_inconnu'] = (elements['version-pc'] || {}).textContent || '';
  }
  console.log(JSON.stringify(v));
}
// ── Le contrat entre le PC et la caisse ─────────────────────────────────────
async function contrat(entree) {
  const out = {};
  if (entree.fragment) {
    const {ctx} = bac([202]);
    ctx.location.hash = entree.fragment;
    out.efface = false;
    ctx.history.replaceState = (_, __, url) => { out.efface = url === ctx.location.pathname; };
    const fetchFaux = ctx.fetch;
    ctx.fetch = async (url, opts) => {
      if (url.endsWith('/api/pos/pair') && opts && opts.body) out.corps = JSON.parse(opts.body);
      return fetchFaux(url, opts);
    };
    await vm.runInContext('tryPairing()', ctx);
    const garde = await ctx.dbGet('settings', 'appairage');
    out.masque_garde = garde && garde.value ? garde.value.masque : null;
  }
  if (entree.appareil) {
    const {ctx} = bac([202]);
    out.en_tete = vm.runInContext(`enTeteAppareil(${JSON.stringify({appareil: entree.appareil, secret: entree.secret})})`, ctx);
  }
  if (entree.depot) {
    const {ctx, journal, elements} = bac([202]);
    vm.runInContext(fonction('exportFichierMarche') + '\n' + fonction('exportSession'), ctx);
    // Sur le réseau en http://, `crypto.subtle` n'existe pas : seul getRandomValues reste.
    ctx.crypto = {getRandomValues: (a) => globalThis.crypto.getRandomValues(a)};
    ctx.TextEncoder = TextEncoder;
    out.fichiers = [];
    ctx.Blob = class { constructor(parts) { out.fichiers.push(parts.join('')); } };
    ctx.URL = {createObjectURL: () => 'blob:essai', revokeObjectURL() {}};
    ctx.document.createElement = () => ({click() { journal.telecharge = (journal.telecharge || 0) + 1; }});
    ctx.getOrCreateDeviceUUID = async () => 'dev-contrat-essai';
    // Une date du jour : le PC refuse un marché daté hors de ses bornes.
    const session = {local_id: 1, date_marche: new Date().toISOString().slice(0, 10), lieu: entree.depot.lieu,
                     started_at: '2026-11-02T06:30:00.000Z', statut: 'ouverte'};
    const ventes = [{offline_uuid: 'mob-contrat-1', session_local_id: 1, lignes: [], total_ttc: 9,
                     mode_paiement: 'especes', created_at: '2026-11-02T08:00:00.000Z'}];
    const store = {1: session, vault: {key: 'vault', value: {appareil: entree.depot.appareil, secret: entree.depot.secret}}};
    // Un produit chargé, dont il reste 2 pots mis en stock au formulaire de clôture.
    const chargement = [{session_local_id: 1, produit_id: 7, produit_nom: 'Miel', unite: 'pot', quantite_chargee: 10}];
    elements.reste_7 = {value: '2'};
    elements.status_7 = {value: 'stock'};
    const gardes = {residus: []};
    ctx.dbGet = async (_, k) => store[k];
    ctx.dbGetAll = async (nom) => (nom === 'ventes' ? ventes : nom === 'chargement' ? chargement : gardes[nom] || []);
    ctx.dbPut = async (nom, v) => { if (gardes[nom]) gardes[nom].push(v); };
    out.depots = [];
    const fetchFaux = ctx.fetch;
    ctx.fetch = async (url, opts) => {
      if (url.endsWith('/api/pos/marche')) {
        out.depots.push({corps: JSON.parse(opts.body), en_tete: opts.headers});
        return {ok: true, status: 200, json: async () => ({ok: true})};
      }
      return fetchFaux(url, opts);
    };
    await vm.runInContext('exportFichierMarche(1)', ctx);
    out.cloturee = session.statut === 'cloturee';
    out.telecharge = journal.telecharge || 0;
    await vm.runInContext('exportSession(1)', ctx);
    out.telecharge_copie = (journal.telecharge || 0) - out.telecharge;
    out.message = journal.toasts[journal.toasts.length - 1] || '';
  }
  return out;
}

if (process.argv[3]) {
  contrat(JSON.parse(process.argv[3]))
    .then(out => console.log(JSON.stringify(out)))
    .catch(e => { console.error(e && e.stack || e); process.exit(1); });
} else {
  main().catch(e => { console.error(e && e.stack || e); process.exit(1); });
}
