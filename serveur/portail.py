"""Portail Scolarité — serveur applicatif.

Serveur HTTP autonome (bibliothèque standard Python 3.10+, SQLite) qui sert les
écrans HTML du portail et une API JSON : authentification, rôles étudiant / agent,
règles du workflow (acheminement, transitions, relances, transferts), notifications,
préférences, coordonnées et pièces justificatives.

    python serveur/portail.py                      démarre sur http://127.0.0.1:8766
    python serveur/portail.py --port 9000
    python serveur/portail.py compte --email prenom.nom@usms.ma --nom "Prénom Nom" --role agent --service centrale
    python serveur/portail.py mot-de-passe --email prenom.nom@usms.ma
    python serveur/portail.py reinitialiser        recrée les données de démonstration
"""
from __future__ import annotations

import argparse
import base64
import email.parser
import email.policy
import hashlib
import hmac
import http.server
import json
import mimetypes
import os
import random
import re
import secrets
import sqlite3
import sys
import threading
import time
import uuid
from datetime import date, datetime
from pathlib import Path
from urllib.parse import parse_qs, quote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import documents  # noqa: E402  (modèles de documents ENSA Khouribga)
import qr  # noqa: E402  (QR codes de vérification)

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = Path(os.environ.get('PORTAIL_DATA', Path(__file__).resolve().parent / 'donnees'))
DAY = 86_400_000
SESSION_MS = 8 * 3600 * 1000
REMEMBER_MS = 30 * 86_400_000
MAX_UPLOAD = 5 * 1024 * 1024
MAX_BODY = 12 * 1024 * 1024
UNIVERSITE = 'ENSA Khouribga — Université Sultan Moulay Slimane'

# ── Référentiel (miroir de assets/portail.js) ─────────────────────────────
SERVICES = {
    'centrale': 'Service de la scolarité',
    'composante': 'Service des examens',
    'diplomes': 'Bureau des diplômes',
    'stages': 'Centre de carrière – stages',
    'accueil': 'Accueil – cartes étudiantes',
}
ANNEES = ['2026-2027', '2025-2026', '2024-2025']


def F(id, label, type, **kw):
    return dict(id=id, label=label, type=type, **kw)


TYPES = {
    'attestation': dict(label='Attestation de scolarité', service='centrale', sla=2, signature=True, instant=True, fields=[
        F('annee', 'Année universitaire', 'select', options=ANNEES, required=True, default=ANNEES[0]),
        F('motif', 'Motif', 'radio', options=['Bourse (Minhaty)', 'Internat / cité universitaire', 'AMO étudiants (AMOE)', 'Allocations familiales', 'Employeur', 'Autre'], required=True, default='Bourse (Minhaty)'),
        F('motif_autre', 'Précisez le motif', 'text', required=True, show=lambda d: d.get('motif') == 'Autre'),
    ]),
    # Relevé en français signé électroniquement : délivré immédiatement. En anglais (visa des relations
    # internationales) ou avec signature manuscrite : traité par le service.
    'releve': dict(label='Relevé de notes', service='composante', sla=5, signature=True,
                   instant=lambda d: d.get('langue') != 'Anglais' and d.get('signature_electronique') is not False, extra=lambda d: 2 if d.get('langue') == 'Anglais' else 0, fields=[
        F('annee', 'Année universitaire', 'select', options=ANNEES, required=True, default=ANNEES[1]),
        F('semestres', 'Semestres concernés', 'checkbox', options=['S1', 'S2', 'S3', 'S4', 'S5', 'S6', 'S7', 'S8', 'S9', 'S10'], required=True, default=[]),
        F('session', 'Session', 'radio', options=['Session normale', 'Session de rattrapage'], required=True, default='Session normale'),
        F('langue', 'Langue', 'radio', options=['Français', 'Anglais'], required=True, default='Français'),
        F('destinataire', 'Établissement destinataire', 'text', required=True, show=lambda d: d.get('langue') == 'Anglais'),
        F('signature_electronique', 'Demander la signature électronique', 'switch', default=True, help='Document signé électroniquement par la direction (cachet, date, code de vérification) et téléchargeable en PDF. Sans cette option : signature manuscrite et cachet.'),
        F('cachet', 'Avec cachet et signature originale', 'switch', default=True, show=lambda d: not d.get('signature_electronique')),
    ]),
    'reussite': dict(label='Attestation de réussite', service='diplomes', sla=7, signature=True, instant=True, fields=[
        F('diplome', 'Diplôme', 'select', options=['Diplôme d’Ingénieur d’État', 'Validation des Années Préparatoires Intégrées (API)', 'Master Informatique et Mathématiques pour la Science des Données'], required=True, default='Diplôme d’Ingénieur d’État'),
        F('annee', 'Année d’obtention', 'select', options=ANNEES, required=True, default=ANNEES[1]),
        F('parcours', 'Filière / spécialité', 'text', required=True),
    ]),
    'convention': dict(label='Convention de stage', service='stages', sla=5, signature=True, cosign=True, student_sign=True, fields=[
        F('type_stage', 'Type de stage', 'select', options=documents.STAGE_TYPES, required=True, default='Stage d’ingénieur adjoint'),
        F('organisme', 'Organisme d’accueil', 'text', required=True),
        F('adresse_org', 'Adresse de l’organisme', 'text', required=True),
        F('tel_org', 'Téléphone de l’organisme', 'text', required=False),
        F('representant', 'Représenté par', 'text', required=False),
        F('fonction_rep', 'Fonction du représentant', 'text', required=False),
        F('tuteur', 'Tuteur en entreprise', 'text', required=True),
        F('tuteur_email', 'E-mail du tuteur', 'email', required=True),
        F('encadrant', 'Encadrant pédagogique (ENSA)', 'text', required=True),
        F('encadrant_email', 'E-mail de l’encadrant pédagogique', 'email', required=False),
        F('theme', 'Thème du stage', 'text', required=False),
        F('debut', 'Date de début', 'date', required=True),
        F('fin', 'Date de fin', 'date', required=True),
        F('etranger', 'Stage à l’étranger', 'switch', default=False),
        F('pays', 'Pays', 'text', required=True, show=lambda d: bool(d.get('etranger'))),
        F('assurance', 'Attestation d’assurance rapatriement', 'file', required=True, show=lambda d: bool(d.get('etranger'))),
    ]),
    'recommandation': dict(label='Recommandation de stage', service='stages', sla=2, signature=True, instant=True, fields=[
        F('civilite_dest', 'Destinataire', 'radio', options=['Monsieur', 'Madame'], required=True, default='Monsieur'),
        F('fonction_dest', 'Fonction du destinataire', 'text', required=True),
        F('organisme', 'Organisme d’accueil', 'text', required=True),
        F('ville', 'Ville', 'text', required=True),
        F('type_stage', 'Type de stage', 'select', options=documents.STAGE_TYPES, required=True, default='Stage d’ingénieur adjoint'),
        F('debut', 'Date de début', 'date', required=True),
        F('fin', 'Date de fin', 'date', required=True),
    ]),
    'carte': dict(label='Duplicata de carte étudiante', service='accueil', sla=3, fields=[
        F('raison', 'Raison', 'radio', options=['Perte', 'Vol', 'Carte abîmée'], required=True, default='Perte'),
        F('declaration', 'Récépissé de déclaration de vol', 'file', required=True, show=lambda d: d.get('raison') == 'Vol'),
        F('photo', 'Nouvelle photo d’identité', 'file', required=False),
    ]),
}
OPEN = ('soumise', 'en_cours', 'info_requise', 'a_signer')
CLOSED = ('prete', 'refusee')
# Transitions proposées par le back-office (file-traitement.html).
# Un document officiel (TYPES[...]['signature']) passe obligatoirement par « a_signer » :
# la signature électronique est apposée au passage a_signer → prete.
TRANSITIONS = {
    'soumise': {'en_cours', 'info_requise', 'refusee'},
    'en_cours': {'prete', 'a_signer', 'info_requise', 'refusee'},
    'info_requise': {'en_cours', 'refusee'},
    'a_signer': {'prete', 'en_cours', 'refusee'},
}
SIGNED_NOTE = 'Document signé électroniquement'


def needs_signature(type_id, data):
    """La demande passe-t-elle par la signature électronique ? (option choisie par l'étudiant)"""
    if isinstance(data, str):
        data = json.loads(data or '{}')
    if not TYPES.get(type_id, {}).get('signature'):
        return False
    if 'signature_electronique' in data:
        return bool(data['signature_electronique'])
    # Demandes antérieures à l'option : signature électronique sauf attestation papier.
    return data.get('format') != 'Papier'
def is_instant(type_id, data):
    """Document pré-signé délivré immédiatement, sans demande ni agent.
    Les options papier et parchemin n'existent plus ; elles ne restent prises en compte que pour les demandes anciennes."""
    if isinstance(data, str):
        data = json.loads(data or '{}')
    instant = TYPES.get(type_id, {}).get('instant')
    if callable(instant):
        instant = instant(data)
    return bool(instant) and data.get('format') != 'Papier' and not data.get('parchemin')


CARD_DAYS = 30  # durée maximale de validité de la carte étudiante provisoire
EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
NAME_RE = re.compile(r'^[^<>&"\'\x00-\x1f]{2,80}$')


def visible(field, data):
    return 'show' not in field or field['show'](data)


def defaults_for(type_id):
    d = {}
    for f in TYPES[type_id]['fields']:
        if 'default' in f:
            d[f['id']] = list(f['default']) if isinstance(f['default'], list) else f['default']
    return d


# ── Jours ouvrés (mêmes règles que le navigateur, heure locale du serveur) ──
def is_weekend(ts):
    return datetime.fromtimestamp(ts / 1000).weekday() >= 5


def add_business_days(ts, n):
    left = n
    while left > 0:
        ts += DAY
        if not is_weekend(ts):
            left -= 1
    return ts


def sla_of(type_id, data):
    t = TYPES[type_id]
    return t['sla'] + (t['extra'](data) if 'extra' in t else 0)


def now_ms():
    return int(time.time() * 1000)


# ── Mots de passe ──────────────────────────────────────────────────────────
def hash_password(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode(), salt, 310_000)
    return salt.hex() + '$' + digest.hex()


def check_password(password, stored):
    if not stored or '$' not in stored:
        hashlib.pbkdf2_hmac('sha256', password.encode(), b'0' * 16, 310_000)  # temps constant
        return False
    salt, digest = stored.split('$', 1)
    other = hashlib.pbkdf2_hmac('sha256', password.encode(), bytes.fromhex(salt), 310_000).hex()
    return hmac.compare_digest(other, digest)


# ── Base de données ────────────────────────────────────────────────────────
SCHEMA = '''
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS users (
  id INTEGER PRIMARY KEY,
  email TEXT NOT NULL UNIQUE COLLATE NOCASE,
  name TEXT NOT NULL,
  role TEXT NOT NULL CHECK (role IN ('etudiant','agent')),
  student_no TEXT UNIQUE,
  programme TEXT,
  service TEXT,
  password TEXT,
  active INTEGER NOT NULL DEFAULT 1,
  prefs TEXT NOT NULL DEFAULT '{"email":true,"sms":false,"push":true}',
  profile TEXT,
  etat_civil TEXT,
  signature TEXT
);
CREATE TABLE IF NOT EXISTS requests (
  id TEXT PRIMARY KEY,
  type TEXT NOT NULL,
  service TEXT NOT NULL,
  student_id INTEGER NOT NULL REFERENCES users(id),
  data TEXT NOT NULL,
  created_at INTEGER NOT NULL,
  status TEXT NOT NULL,
  agent_id INTEGER REFERENCES users(id),
  closed_at INTEGER,
  last_reminder_at INTEGER,
  signature TEXT,
  cosign TEXT
);
CREATE INDEX IF NOT EXISTS requests_student ON requests(student_id);
CREATE TABLE IF NOT EXISTS history (
  id INTEGER PRIMARY KEY,
  request_id TEXT NOT NULL REFERENCES requests(id) ON DELETE CASCADE,
  status TEXT,
  auto INTEGER NOT NULL DEFAULT 0,
  at INTEGER NOT NULL,
  by_name TEXT NOT NULL,
  by_id INTEGER REFERENCES users(id),
  note TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS history_request ON history(request_id);
CREATE TABLE IF NOT EXISTS notifications (
  id TEXT PRIMARY KEY,
  recipient_id INTEGER NOT NULL REFERENCES users(id),
  request_id TEXT NOT NULL REFERENCES requests(id) ON DELETE CASCADE,
  at INTEGER NOT NULL,
  kind TEXT NOT NULL,
  title TEXT NOT NULL,
  body TEXT NOT NULL,
  read INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS notifications_recipient ON notifications(recipient_id);
CREATE TABLE IF NOT EXISTS files (
  id TEXT PRIMARY KEY,
  request_id TEXT REFERENCES requests(id) ON DELETE CASCADE,
  field TEXT NOT NULL,
  name TEXT NOT NULL,
  mime TEXT NOT NULL,
  size INTEGER NOT NULL,
  uploaded_by INTEGER NOT NULL REFERENCES users(id),
  at INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
  token_hash TEXT PRIMARY KEY,
  user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
  espace TEXT NOT NULL,
  expires INTEGER NOT NULL
);
'''

_lock = threading.RLock()
_conn = None


def db():
    global _conn
    if _conn is None:
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        (DATA_DIR / 'fichiers').mkdir(exist_ok=True)
        _conn = sqlite3.connect(DATA_DIR / 'portail.sqlite', check_same_thread=False, isolation_level=None)
        _conn.row_factory = sqlite3.Row
        _conn.execute('PRAGMA foreign_keys = ON')
        _conn.execute('PRAGMA journal_mode = WAL')
        _conn.executescript(SCHEMA)
        cols = {row[1] for row in _conn.execute('PRAGMA table_info(users)')}
        if 'etat_civil' not in cols:  # base créée avant l'ajout des documents
            _conn.execute('ALTER TABLE users ADD COLUMN etat_civil TEXT')
        if 'signature' not in {row[1] for row in _conn.execute('PRAGMA table_info(requests)')}:  # base antérieure à la signature électronique
            _conn.execute('ALTER TABLE requests ADD COLUMN signature TEXT')
        if 'cosign' not in {row[1] for row in _conn.execute('PRAGMA table_info(requests)')}:  # signatures de l'encadrant et de l'étudiant
            _conn.execute('ALTER TABLE requests ADD COLUMN cosign TEXT')
        if 'signature' not in {row[1] for row in _conn.execute('PRAGMA table_info(users)')}:  # signature personnelle de l'étudiant
            _conn.execute('ALTER TABLE users ADD COLUMN signature TEXT')
        _conn.execute('INSERT OR IGNORE INTO meta(key, value) VALUES(?, ?)', ('sign_key', secrets.token_hex(32)))
    return _conn


class tx:
    """Transaction exclusive : toutes les écritures d'une opération ou aucune."""
    def __enter__(self):
        _lock.acquire()
        db().execute('BEGIN IMMEDIATE')
        return db()

    def __exit__(self, exc_type, *_):
        try:
            db().execute('ROLLBACK' if exc_type else 'COMMIT')
        finally:
            _lock.release()


def meta_get(key, default=None):
    row = db().execute('SELECT value FROM meta WHERE key = ?', (key,)).fetchone()
    return row['value'] if row else default


def meta_set(c, key, value):
    c.execute('INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value', (key, str(value)))


# ── Signature électronique ─────────────────────────────────────────────────
def sign_request(c, r, at, applied_by):
    """Appose la signature électronique de l'administration sur une demande (ligne requests).

    Le code de vérification est un HMAC-SHA256 (clé propre à l'installation) du contenu
    signé : référence, type, données saisies, étudiant, signataire et horodatage. Toute
    modification ultérieure de la demande invalide la signature (voir verify_signature)."""
    key = sign_key(c)
    mention, qualite, nom = documents.SIGNATAIRE
    sig = {'name': nom, 'title': qualite, 'mention': mention, 'at': at, 'by': applied_by}
    sig['code'] = signature_code(key, r, sig)
    c.execute('UPDATE requests SET signature = ? WHERE id = ?', (json.dumps(sig, ensure_ascii=False), r['id']))
    return sig


def sign_key(c=None):
    """Clé HMAC propre à l'installation (créée à l'ouverture de la base)."""
    return meta_get('sign_key')


def _code(msg, n=20):
    digest = hmac.new(bytes.fromhex(sign_key()), msg.encode(), hashlib.sha256).hexdigest().upper()[:n]
    return '-'.join(digest[k:k + 4] for k in range(0, n, 4))


def doc_code(r):
    """Code d'authenticité d'un document délivré sans signature électronique (contenu scellé)."""
    return _code('|'.join(['doc', r['id'], r['type'], r['data'], str(r['student_id'])]))


def card_code(r):
    """Code de la carte étudiante provisoire liée à une demande de duplicata."""
    return _code('|'.join(['carte', r['id'], str(r['student_id']), str(r['created_at'])]))


def cosign_token(rid):
    """Jeton du lien de signature envoyé à l'encadrant pédagogique (128 bits, non devinable)."""
    return hmac.new(bytes.fromhex(sign_key()), ('encadrant|' + rid).encode(), hashlib.sha256).hexdigest()[:32]


def party_code(rid, role, img, at):
    """Code d'une signature manuscrite numérisée (encadrant ou étudiant) apposée sur une demande."""
    return _code('|'.join(['cosign', rid, role, hashlib.sha256(img.encode()).hexdigest(), str(at)]))


def cosign_of(r):
    """Signatures complémentaires vérifiées : {'encadrant': {...}, 'etudiant': {...}} (entrées altérées ignorées)."""
    try:
        raw = json.loads(r['cosign'] or '{}')
    except (TypeError, ValueError):
        return {}
    return {role: v for role, v in raw.items()
            if isinstance(v, dict) and hmac.compare_digest(v.get('code', ''), party_code(r['id'], role, v.get('img', ''), v.get('at')))}


def verification_code(r):
    """Code imprimé (et encodé dans le QR) sur un document délivré."""
    sig = verify_signature(r)
    return sig['code'] if sig else doc_code(r)


def signature_code(key, r, sig):
    msg = '|'.join([r['id'], r['type'], r['data'], str(r['student_id']), sig['name'], str(sig['at'])])
    digest = hmac.new(bytes.fromhex(key), msg.encode(), hashlib.sha256).hexdigest().upper()[:20]
    return '-'.join(digest[k:k + 4] for k in range(0, 20, 4))


def verify_signature(r):
    """Signature présente et intègre pour cette demande ? (dict de la signature, sinon None)"""
    if not r['signature']:
        return None
    sig = json.loads(r['signature'])
    key = sign_key()
    return sig if key and hmac.compare_digest(sig.get('code', ''), signature_code(key, r, sig)) else None


def backfill_signatures():
    """Demandes déjà prêtes avant l'introduction de la signature : signées à leur date de clôture.
    Conventions en attente de signature : pré-signées par la direction."""
    with tx() as c:
        for r in c.execute("SELECT * FROM requests WHERE status = 'prete' AND signature IS NULL").fetchall():
            if needs_signature(r['type'], r['data']):
                sign_request(c, r, r['closed_at'] or now_ms(), 'Reprise des données')
        for r in c.execute("SELECT * FROM requests WHERE status = 'a_signer' AND type = 'convention' AND signature IS NULL").fetchall():
            sign_request(c, r, now_ms(), 'Pré-signature automatique')


class ApiError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status
        self.message = message


# ── Comptes et démonstration ───────────────────────────────────────────────
# Domaines : étudiants @usms.ac.ma, personnel @usms.ma (USMS — ENSA Khouribga).
STUDENT_DOMAIN = 'usms.ac.ma'
DEMO_STUDENT = dict(email='salma.benali@usms.ac.ma', name='Salma Benali', student_no='R130418726', programme='Génie Informatique — 3e année',
                    etat_civil=dict(civilite='Mademoiselle', prenom='Salma', nom='Benali', cin='BE912345', naissance='2003-04-12', lieu='Khouribga'))
DEMO_STUDENT_2 = dict(email='youssef.alaoui@usms.ac.ma', name='Youssef Alaoui', student_no='R142067315', programme='Informatique et Ingénierie des Données — 2e année',
                      etat_civil=dict(civilite='Monsieur', prenom='Youssef', nom='Alaoui', cin='Q345678', naissance='2004-09-30', lieu='Beni Mellal'))
DEMO_AGENTS = [
    dict(email='samira.haddad@usms.ma', name='Samira Haddad', service='centrale'),
    dict(email='karim.bennani@usms.ma', name='Karim Bennani', service='composante'),
    dict(email='nadia.tazi@usms.ma', name='Nadia Tazi', service='diplomes'),
    dict(email='hamid.ouazzani@usms.ma', name='Hamid Ouazzani', service='stages'),
]
# (prénom, nom, civilité) des étudiants des données d'exemple.
STUDENTS = [('Imane', 'El Idrissi', 'F'), ('Omar', 'Bouzidi', 'M'), ('Hiba', 'Chraibi', 'F'), ('Anas', 'Lahlou', 'M'), ('Aya', 'Benjelloun', 'F'),
            ('Mehdi', 'Amrani', 'M'), ('Khadija', 'Ait Taleb', 'F'), ('Yassine', 'Berrada', 'M'), ('Aminata', 'Diallo', 'F'), ('Oumaima', 'Fassi', 'F'),
            ('Karim', 'Mansouri', 'M'), ('Meryem', 'Bakkali', 'F'), ('Hamza', 'Naciri', 'M'), ('Zineb', 'Kettani', 'F'), ('Rayan', 'Haddou', 'M'),
            ('Ilyas', 'Ouahbi', 'M'), ('Fatima Zahra', 'Rami', 'F')]
VILLES = ['Khouribga', 'Casablanca', 'Rabat', 'Beni Mellal', 'El Jadida', 'Marrakech', 'Fès', 'Settat', 'Oued Zem', 'Agadir']
# Formation ENSA Khouribga : 2 années préparatoires intégrées (API) + 3 années de cycle ingénieur (S5–S10), et un Master.
FILIERES = [
    'Génie Informatique',
    'Informatique et Ingénierie des Données',
    'Génie Électrique',
    'Ingénierie des Réseaux Intelligents et Cybersécurité',
    'Génie des Procédés, de l’Énergie et de l’Environnement',
    'Management et Gouvernance des Systèmes d’Information',
    'Génie Industriel',
]
PROGRAMMES = (['Années Préparatoires Intégrées — API 1', 'Années Préparatoires Intégrées — API 2']
              + [f'{f} — {n}{"re" if n == 1 else "e"} année' for f in FILIERES for n in (1, 2, 3)]
              + ['Master Informatique et Mathématiques pour la Science des Données — 1re année'])


def slug(name):
    table = str.maketrans('àâäéèêëîïôöùûüçÉÈÎÏÔÖ', 'aaaeeeeiioouuucEEIIOO')
    return re.sub(r'[^a-z]+', '.', name.translate(table).lower()).strip('.')


def upsert_user(c, email, name, role, password=None, student_no=None, programme=None, service=None, etat_civil=None):
    row = c.execute('SELECT id FROM users WHERE email = ?', (email,)).fetchone()
    pw = hash_password(password) if password else None
    civil = json.dumps(etat_civil, ensure_ascii=False) if etat_civil else None
    if row:
        c.execute('UPDATE users SET name=?, role=?, student_no=?, programme=?, service=?, password=COALESCE(?, password), etat_civil=COALESCE(?, etat_civil), active=1 WHERE id=?',
                  (name, role, student_no, programme, service, pw, civil, row['id']))
        return row['id']
    return c.execute('INSERT INTO users(email, name, role, student_no, programme, service, password, etat_civil) VALUES(?,?,?,?,?,?,?,?)',
                     (email, name, role, student_no, programme, service, pw, civil)).lastrowid


def create_demo_accounts(c):
    """Crée les comptes de démonstration ; renvoie les identifiants en clair (une seule fois)."""
    lines = []
    for spec, role in [(DEMO_STUDENT, 'etudiant'), (DEMO_STUDENT_2, 'etudiant')] + [(a, 'agent') for a in DEMO_AGENTS]:
        pw = secrets.token_urlsafe(9)
        upsert_user(c, spec['email'], spec['name'], role, pw, spec.get('student_no'), spec.get('programme'), spec.get('service'), spec.get('etat_civil'))
        lines.append(f"{'Étudiant·e' if role == 'etudiant' else 'Agent':12} {spec['email']:34} {pw}")
    r = random.Random(7)
    for prenom, nom, sexe in STUDENTS:
        # Étudiants des données d'exemple : pas de mot de passe, connexion impossible.
        name = f'{prenom} {nom}'
        civil = dict(civilite='Monsieur' if sexe == 'M' else 'Mademoiselle', prenom=prenom, nom=nom,
                     cin=r.choice('ABCDEFGHJKLMQRSTUWX') + str(100_000 + r.randrange(900_000)),
                     naissance=f'{r.randint(2001, 2007)}-{r.randint(1, 12):02d}-{r.randint(1, 28):02d}', lieu=r.choice(VILLES))
        upsert_user(c, slug(name) + '@' + STUDENT_DOMAIN, name, 'etudiant', None,
                    'R1' + str(10_000_000 + r.randrange(90_000_000)), r.choice(PROGRAMMES), etat_civil=civil)
    return lines


def demo_signature_png(seed):
    """Paraphe manuscrit factice (PNG en data URL) pour les conventions signées des données de démonstration."""
    import math
    import struct
    import zlib
    w, h = 220, 70
    rr = random.Random(seed)
    amp = [rr.uniform(6, 16) for _ in range(3)]
    freq = [rr.uniform(.04, .11) for _ in range(3)]
    px = bytearray(b'\xff' * (w * h))
    for x in range(12, w - 12):
        y = h / 2 + sum(amp[i] * math.sin(freq[i] * x + i * 1.7) for i in range(3)) / 2
        for dy in (-1, 0, 1):
            yy = int(y) + dy
            if 0 <= yy < h:
                px[yy * w + x] = 35
    raw = b''.join(b'\x00' + bytes(px[y * w:(y + 1) * w]) for y in range(h))

    def chunk(tag, data):
        return struct.pack('>I', len(data)) + tag + data + struct.pack('>I', zlib.crc32(tag + data) & 0xffffffff)
    png = b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 0, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b'')
    return 'data:image/png;base64,' + base64.b64encode(png).decode()


def seed_requests(c):
    """Jeu de données de démonstration (même scénario que l'ancien prototype navigateur)."""
    c.execute('DELETE FROM notifications'); c.execute('DELETE FROM history'); c.execute('DELETE FROM files'); c.execute('DELETE FROM requests')
    for f in (DATA_DIR / 'fichiers').glob('*'):
        f.unlink(missing_ok=True)
    r = random.Random(20261015)
    now = now_ms()
    agents = {row['name']: row['id'] for row in c.execute("SELECT id, name FROM users WHERE role='agent'")}
    agent_names = [a['name'] for a in DEMO_AGENTS if a['name'] in agents] or list(agents)
    others = [dict(row) for row in c.execute("SELECT id, name FROM users WHERE role='etudiant' AND password IS NULL")]
    seq = 300
    weights = [('attestation', .26), ('releve', .30), ('convention', .14), ('recommandation', .08), ('reussite', .10), ('carte', .12)]

    def pick_type():
        x, acc = r.random(), 0
        for tid, w in weights:
            acc += w
            if x <= acc:
                return tid
        return 'attestation'

    def demo_data(tid):
        d = defaults_for(tid)
        if 'signature_electronique' in d and r.random() < .25:
            d['signature_electronique'] = False
        if tid == 'releve':
            d['semestres'] = ['S5', 'S6'] if r.random() > .5 else ['S7']
            if r.random() < .45:  # relevé en anglais : traité par le service (visa des relations internationales)
                d.update(langue='Anglais', destinataire=r.choice(['Université Laval (Québec)', 'Politecnico di Milano', 'Université de Montréal', 'TU Munich']))
        if tid == 'reussite':
            d['parcours'] = r.choice(FILIERES)
        if tid == 'convention':
            d['encadrant'] = r.choice(['Pr. Hamza Khalfi', 'Pr. Nadia Benmoussa', 'Pr. Rachid Ait Ali'])
        if tid in ('convention', 'recommandation'):
            org, ville = r.choice([('OCP Group', 'Khouribga'), ('Capgemini Maroc', 'Casablanca'), ('CGI Maroc', 'Rabat'), ('Maroc Telecom', 'Rabat'),
                                   ('ONEE', 'Casablanca'), ('Inwi', 'Casablanca'), ('Lydec', 'Casablanca')])
            d.update(organisme=org, debut='2027-07-01', fin='2027-08-31')
            if tid == 'convention':
                d.update(adresse_org=f'{ville}, Maroc', tuteur='M. Berrada', tuteur_email='tuteur@organisme.ma')
            else:
                d.update(fonction_dest='Directeur des Ressources Humaines', ville=ville)
        return d

    def insert(tid, student, data, created, status, agent, closed, hist):
        nonlocal seq
        seq += 1
        rid = f'DEM-{datetime.fromtimestamp(now / 1000).year}-{seq:04d}'
        c.execute('INSERT INTO requests(id, type, service, student_id, data, created_at, status, agent_id, closed_at) VALUES(?,?,?,?,?,?,?,?,?)',
                  (rid, tid, TYPES[tid]['service'], student['id'], json.dumps(data, ensure_ascii=False), created, status, agents.get(agent), closed))
        hist = [('soumise', 0, created, student['name'], '')] + \
               [(None, 1, created + 60000, 'Flux automatique', f"Acheminée vers {SERVICES[TYPES[tid]['service']]} · délai cible {sla_of(tid, data)} j ouvrés")] + hist
        if needs_signature(tid, data):  # documents officiels : passage par la signature avant « prête »
            out = []
            for h in hist:
                if h[0] == 'prete':
                    out.append(('a_signer', 0, h[2] - 2 * 3_600_000, h[3], ''))
                    h = (h[0], h[1], h[2], h[3], (h[4] + ' ' if h[4] else '') + SIGNED_NOTE + '.')
                out.append(h)
            hist = out
        for st, auto, at, by, note in hist:
            c.execute('INSERT INTO history(request_id, status, auto, at, by_name, by_id, note) VALUES(?,?,?,?,?,?,?)', (rid, st, auto, at, by, agents.get(by), note))
        if status == 'prete' and needs_signature(tid, data):
            sign_request(c, c.execute('SELECT * FROM requests WHERE id = ?', (rid,)).fetchone(), closed, agent)
        elif status == 'a_signer' and tid == 'convention':
            sign_request(c, c.execute('SELECT * FROM requests WHERE id = ?', (rid,)).fetchone(), hist[-1][2], 'Pré-signature automatique')
        return rid

    def new_row(tid, student, data, created, status, agent=None, closed=None):
        nonlocal seq
        seq += 1
        rid = f'DEM-{datetime.fromtimestamp(now / 1000).year}-{seq:04d}'
        c.execute('INSERT INTO requests(id, type, service, student_id, data, created_at, status, agent_id, closed_at) VALUES(?,?,?,?,?,?,?,?,?)',
                  (rid, tid, TYPES[tid]['service'], student['id'], json.dumps(data, ensure_ascii=False), created, status, agents.get(agent), closed))
        add_history(c, rid, 'soumise', created, student['name'], student['id'])
        return rid

    def row_of(rid):
        return c.execute('SELECT * FROM requests WHERE id = ?', (rid,)).fetchone()

    def auto_deliver(tid, student, data, created):
        """Document pré-signé : délivré une seconde après la saisie, sans agent (comme create_request)."""
        at = created + 1000
        rid = new_row(tid, student, data, created, 'prete', None, at)
        sig = sign_request(c, row_of(rid), at, 'Délivrance automatique')
        add_history(c, rid, 'prete', at, 'Flux automatique', None,
                    f'Document pré-signé délivré automatiquement. {SIGNED_NOTE} par {sig["name"]} · code {sig["code"]}.')
        return rid

    def presigned_convention(student, data, created, signed_at=None):
        """Convention pré-signée par la direction ; signée ensuite par l'encadrant si signed_at est donné."""
        at = created + 1000
        rid = new_row('convention', student, data, created, 'a_signer')
        sign_request(c, row_of(rid), at, 'Pré-signature automatique')
        add_history(c, rid, 'a_signer', at, 'Flux automatique', None,
                    f'Convention pré-signée par la direction. En attente de la signature de l’encadrant pédagogique ({data.get("encadrant", "")}).')
        if signed_at:
            name = data.get('encadrant') or 'Encadrant pédagogique'
            img = demo_signature_png(rid)
            cos = {'encadrant': {'name': name, 'img': img, 'at': signed_at, 'code': party_code(rid, 'encadrant', img, signed_at)}}
            c.execute("UPDATE requests SET status='prete', closed_at=?, cosign=? WHERE id=?", (signed_at, json.dumps(cos, ensure_ascii=False), rid))
            add_history(c, rid, 'prete', signed_at, name, None, f'Signée par l’encadrant pédagogique ({name}). Convention complète, {SIGNED_NOTE.lower()} par la direction.')
        return rid

    for _ in range(64):
        tid = pick_type()
        sla = sla_of(tid, defaults_for(tid))
        age = int(r.random() * 84 * r.random() + r.random() * 6)
        created = now - age * DAY - int(r.random() * 8) * 3_600_000
        student = r.choice(others) if others else None
        if not student:
            break
        data = demo_data(tid)
        if is_instant(tid, data):
            auto_deliver(tid, student, data, created)
            continue
        if TYPES[tid].get('cosign'):
            signed = age >= 3 and r.random() < .8
            presigned_convention(student, data, created, created + int((1 + r.random() * min(age - 1, 10)) * DAY) if signed else None)
            continue
        sla = sla_of(tid, data)
        agent = r.choice(agent_names)
        take_at = min(now - 3_600_000, add_business_days(created, 1) - int(r.random() * 20) * 3_600_000)
        hist, status, closed, assigned = [], 'soumise', None, None
        if age > 16:
            proc = max(1, round(sla * (0.3 + r.random() * 1.2)))
            closed = min(now - DAY, add_business_days(created, proc))
            assigned = agent
            hist.append(('en_cours', 0, min(take_at, closed - 3_600_000), agent, ''))
            refused = r.random() < .1
            status = 'refusee' if refused else 'prete'
            hist.append((status, 0, closed, agent, 'Dossier incomplet : pièce justificative manquante.' if refused else ''))
        elif age > 2:
            x = r.random()
            assigned = agent
            hist.append(('en_cours', 0, take_at, agent, ''))
            if x < .18:
                status = 'info_requise'
                hist.append(('info_requise', 0, take_at + 5 * 3_600_000, agent, 'Merci de joindre la pièce justificative demandée.'))
            elif x < .30 and needs_signature(tid, data):
                status = 'a_signer'
                hist.append(('a_signer', 0, take_at + 20 * 3_600_000, agent, ''))
            elif x < .45:
                status = 'prete'
                closed = min(now - 3_600_000, add_business_days(created, max(1, round(sla * (.5 + r.random())))))
                hist.append(('prete', 0, closed, agent, ''))
            else:
                status = 'en_cours'
        elif r.random() < .45 and age >= 1:
            assigned, status = agent, 'en_cours'
            hist.append(('en_cours', 0, take_at, agent, ''))
        insert(tid, student, data, created, status, assigned, closed, hist)

    me = c.execute('SELECT id, name FROM users WHERE email = ?', (DEMO_STUDENT['email'],)).fetchone()
    if not me:
        return

    def notif(rid, at, kind, title, body, read):
        c.execute('INSERT INTO notifications(id, recipient_id, request_id, at, kind, title, body, read) VALUES(?,?,?,?,?,?,?,?)',
                  (uuid.uuid4().hex[:12], me['id'], rid, at, kind, title, body, int(read)))

    def mine(tid, age_days, steps, extra):
        created = now - age_days * DAY - 3 * 3_600_000
        data = {**defaults_for(tid), **extra}
        hist, status, agent, closed = [], 'soumise', None, None
        for st, hours, by, *note in steps:
            at = created + hours * 3_600_000
            hist.append((st, 0, at, by, note[0] if note else ''))
            status = st
            if st == 'en_cours':
                agent = by
            if st in CLOSED:
                closed = at
        rid = insert(tid, dict(me), data, created, status, agent, closed, hist)
        return rid, created, hist

    me = dict(me)
    # Documents pré-signés : téléchargés aussitôt.
    ac = now - 21 * DAY - 3 * 3_600_000
    a = auto_deliver('attestation', me, {**defaults_for('attestation'), 'motif': 'Bourse (Minhaty)'}, ac)
    bc = now - 9 * DAY - 5 * 3_600_000
    b = auto_deliver('releve', me, {**defaults_for('releve'), 'semestres': ['S5', 'S6'], 'annee': ANNEES[1]}, bc)
    # Relevé en anglais : traité par le Service des examens, complément demandé.
    cc_, ccc, chh = mine('releve', 4, [('en_cours', 22, 'Karim Bennani'), ('info_requise', 30, 'Karim Bennani', 'Souhaitez-vous le relevé de la session normale ou celui intégrant le rattrapage du S7 ? Merci de préciser.')],
                         {'semestres': ['S7'], 'annee': ANNEES[1], 'langue': 'Anglais', 'destinataire': 'Université Laval (Québec)'})
    # Convention : pré-signée par la direction, en attente de l'encadrant.
    dc = now - 2 * DAY - 3 * 3_600_000
    d = presigned_convention(me, {**defaults_for('convention'), 'organisme': 'OCP Group — site de Khouribga', 'adresse_org': 'Avenue Hassan II - Khouribga Maroc', 'tel_org': '0523 491 515', 'tuteur': 'Mme Chraibi', 'tuteur_email': 'l.chraibi@ocpgroup.ma', 'encadrant': 'Pr. Hamza Khalfi', 'theme': 'Tableau de bord de suivi de la production', 'debut': '2027-01-11', 'fin': '2027-04-30'}, dc)
    notif(a, ac + 1000, 'prete', 'Document prêt', 'Attestation de scolarité : document signé disponible en téléchargement.', True)
    notif(b, bc + 1000, 'prete', 'Document prêt', 'Relevé de notes : document signé disponible en téléchargement.', True)
    notif(cc_, ccc + 60000, 'soumise', 'Demande reçue', 'Relevé de notes (anglais) : transmis au Service des examens.', True)
    notif(cc_, chh[-1][2], 'info_requise', 'Information complémentaire requise', 'Relevé de notes : ' + chh[-1][4], False)
    notif(d, dc + 1000, 'a_signer', 'Convention pré-signée', 'Convention de stage : pré-signée par la direction. Transmettez le lien de signature à votre encadrant pédagogique depuis « Mes demandes ».', False)
    meta_set(c, 'seq', seq)


def initialise(demo=True):
    """Premier démarrage : comptes et (facultativement) données de démonstration."""
    if meta_get('initialised'):
        return None
    with tx() as c:
        lines = create_demo_accounts(c) if demo else []
        if demo:
            seed_requests(c)
        meta_set(c, 'demo', '1' if demo else '0')
        meta_set(c, 'initialised', now_ms())
    if lines:
        path = DATA_DIR / 'comptes-demo.txt'
        path.write_text('Portail Scolarité — comptes de démonstration (mots de passe générés au premier démarrage)\n'
                        'Ne publiez pas ce fichier. Changez un mot de passe : python serveur/portail.py mot-de-passe --email ...\n\n'
                        + '\n'.join(lines) + '\n', encoding='utf-8')
    return lines


# ── Sérialisation vers le format attendu par assets/portail.js ────────────
def initials(name):
    parts = [p for p in re.split(r'[\s\-]+', name) if p]
    return ((parts[0][0] if parts else '') + (parts[-1][0] if len(parts) > 1 else '')).upper()


def serialize_requests(where, params, viewer_role):
    c = db()
    rows = c.execute(f'''SELECT r.*, s.name AS s_name, s.student_no AS s_no, s.programme AS s_prog, a.name AS a_name
                         FROM requests r JOIN users s ON s.id = r.student_id LEFT JOIN users a ON a.id = r.agent_id
                         WHERE {where}''', params).fetchall()
    if not rows:
        return []
    ids = [r['id'] for r in rows]
    marks = ','.join('?' * len(ids))
    hist, files = {}, {}
    for h in c.execute(f'SELECT * FROM history WHERE request_id IN ({marks}) ORDER BY at, id', ids):
        item = {'at': h['at'], 'by': h['by_name'], 'note': h['note']}
        if h['auto']:
            item['auto'] = True
        if h['status']:
            item['status'] = h['status']
        hist.setdefault(h['request_id'], []).append(item)
    for f in c.execute(f'SELECT id, request_id, field, name, size FROM files WHERE request_id IN ({marks}) ORDER BY at', ids):
        files.setdefault(f['request_id'], []).append({'id': f['id'], 'field': f['field'], 'name': f['name'], 'size': f['size']})
    out = []
    for r in rows:
        out.append({
            'id': r['id'], 'type': r['type'], 'service': r['service'],
            'student': {'id': r['s_no'], 'name': r['s_name'], 'programme': r['s_prog'] or ''},
            'data': json.loads(r['data']), 'createdAt': r['created_at'], 'status': r['status'],
            'agent': r['a_name'], 'closedAt': r['closed_at'], 'lastReminderAt': r['last_reminder_at'],
            'history': hist.get(r['id'], []), 'files': files.get(r['id'], []),
            'needsSignature': needs_signature(r['type'], r['data']), 'signature': public_signature(r),
            # Délivrée sans agent (une demande traitée par un service avant la délivrance immédiate ne l'est pas).
            'instant': is_instant(r['type'], r['data']) and not r['a_name'], 'verifyCode': public_verify_code(r),
            **cosign_view(r, viewer_role),
        })
    return out


def public_verify_code(r):
    if r['status'] == 'prete' and documents.has_document(r['type'], json.loads(r['data'])):
        return verification_code(r)
    if r['type'] == 'carte' and r['status'] in OPEN:
        return card_code(r)
    return None


def cosign_view(r, viewer_role):
    """Signatures de l'encadrant et de l'étudiant, et lien de signature (convention)."""
    t = TYPES.get(r['type'], {})
    if not (t.get('cosign') or t.get('student_sign')):
        return {}
    signed = cosign_of(r)
    view = {'studentSign': {'at': signed['etudiant']['at']} if 'etudiant' in signed else None}
    if t.get('cosign'):
        data = json.loads(r['data'])
        enc = signed.get('encadrant')
        view['cosign'] = {'name': data.get('encadrant') or '', 'email': data.get('encadrant_email') or '',
                          'signedAt': enc['at'] if enc else None, 'signedBy': enc['name'] if enc else None,
                          'url': ('/signer.html?ref=' + quote(r['id']) + '&t=' + cosign_token(r['id'])) if r['status'] == 'a_signer' else None}
    return view


def public_signature(r):
    sig = verify_signature(r) if r['status'] in ('prete', 'a_signer') else None
    return {k: sig[k] for k in ('name', 'title', 'at', 'code')} if sig else None


def state_for(user):
    c = db()
    agents = [row['name'] for row in c.execute("SELECT name FROM users WHERE role='agent' AND active=1 ORDER BY name")]
    base = {'version': 1, 'role': user['role'], 'demo': meta_get('demo') == '1', 'agents': agents}
    if user['role'] == 'etudiant':
        prefs = json.loads(user['prefs'])
        base.update(
            me={'id': user['student_no'], 'name': user['name'], 'initials': initials(user['name']), 'programme': user['programme'] or '', 'email': user['email'],
                'civil': json.loads(user['etat_civil']) if user['etat_civil'] else {},
                'signature': json.loads(user['signature']) if user['signature'] else None},
            requests=serialize_requests('r.student_id = ?', (user['id'],), 'etudiant'),
            notifications=[{'id': n['id'], 'reqId': n['request_id'], 'at': n['at'], 'kind': n['kind'], 'title': n['title'], 'body': n['body'], 'read': bool(n['read'])}
                           for n in c.execute('SELECT * FROM notifications WHERE recipient_id = ? ORDER BY at', (user['id'],))],
            prefs=prefs, profile=json.loads(user['profile']) if user['profile'] else None)
    else:
        base.update(
            agent={'name': user['name'], 'initials': initials(user['name']), 'service': SERVICES.get(user['service'], 'Scolarité')},
            requests=serialize_requests('1 = 1', (), 'agent'),
            notifications=[], prefs={}, profile=None)
    return base


# ── Règles métier ──────────────────────────────────────────────────────────
def fmt_date(ts):
    mois = ['janv.', 'févr.', 'mars', 'avr.', 'mai', 'juin', 'juil.', 'août', 'sept.', 'oct.', 'nov.', 'déc.']
    d = datetime.fromtimestamp(ts / 1000)
    return f'{d.day} {mois[d.month - 1]} {d.year}'


def notify(c, request_id, student_id, kind, title, body, at=None):
    c.execute('INSERT INTO notifications(id, recipient_id, request_id, at, kind, title, body) VALUES(?,?,?,?,?,?,?)',
              (uuid.uuid4().hex[:12], student_id, request_id, at or now_ms(), kind, title, body))


def add_history(c, rid, status, at, by_name, by_id, note='', auto=False):
    c.execute('INSERT INTO history(request_id, status, auto, at, by_name, by_id, note) VALUES(?,?,?,?,?,?,?)',
              (rid, status, int(auto), at, by_name, by_id, note or ''))


def clean_text(value, limit, label):
    if value is None:
        return ''
    if not isinstance(value, str):
        raise ApiError(400, f'{label} : valeur invalide.')
    value = value.strip()
    if len(value) > limit:
        raise ApiError(400, f'{label} : {limit} caractères maximum.')
    return value


def validate_request_data(type_id, raw, uploaded_fields):
    if type_id not in TYPES:
        raise ApiError(400, 'Type de document inconnu.')
    if not isinstance(raw, dict):
        raise ApiError(400, 'Données invalides.')
    t = TYPES[type_id]
    data = {}
    # Visibilité calculée sur les valeurs brutes, comme dans le formulaire.
    for f in t['fields']:
        if not visible(f, raw):
            continue
        k, v, kind = f['id'], raw.get(f['id']), f['type']
        empty = v is None or (isinstance(v, str) and not v.strip()) or (isinstance(v, list) and not v)
        if kind == 'file':
            if k in uploaded_fields:
                data[k] = uploaded_fields[k]
            elif f.get('required'):
                raise ApiError(400, f'{f["label"]} : ce justificatif est obligatoire.')
            continue
        if empty:
            if f.get('required'):
                raise ApiError(400, f'{f["label"]} : ce champ est obligatoire.')
            if kind == 'switch':
                data[k] = False
            continue
        if kind in ('select', 'radio'):
            if v not in f['options']:
                raise ApiError(400, f'{f["label"]} : valeur non autorisée.')
        elif kind == 'checkbox':
            if not isinstance(v, list) or any(x not in f['options'] for x in v):
                raise ApiError(400, f'{f["label"]} : valeur non autorisée.')
            v = [o for o in f['options'] if o in v]
        elif kind == 'switch':
            v = bool(v)
        elif kind == 'number':
            if isinstance(v, bool) or not isinstance(v, (int, float)) or int(v) != v or not f['min'] <= v <= f['max']:
                raise ApiError(400, f'{f["label"]} : entier entre {f["min"]} et {f["max"]}.')
            v = int(v)
        elif kind == 'email':
            v = clean_text(v, 254, f['label'])
            if not EMAIL_RE.match(v):
                raise ApiError(400, f'{f["label"]} : adresse e-mail invalide.')
        elif kind == 'date':
            try:
                date.fromisoformat(v)
            except (TypeError, ValueError):
                raise ApiError(400, f'{f["label"]} : date invalide.')
        else:
            v = clean_text(v, 1000 if kind == 'textarea' else 200, f['label'])
        data[k] = v
    if data.get('debut') and data.get('fin') and data['fin'] <= data['debut']:
        raise ApiError(400, 'La date de fin doit suivre la date de début.')
    comment = clean_text(raw.get('commentaire'), 1000, 'Commentaire')
    if comment:
        data['commentaire'] = comment
    return data


ALLOWED_MIME = {'application/pdf': b'%PDF', 'image/png': b'\x89PNG', 'image/jpeg': b'\xff\xd8\xff'}


def store_upload(c, part, user_id, field, rid=None):
    content = part['content']
    if not content:
        return None
    if len(content) > MAX_UPLOAD:
        raise ApiError(413, f'« {part["filename"]} » dépasse 5 Mo.')
    mime = next((m for m, sig in ALLOWED_MIME.items() if content.startswith(sig)), None)
    if not mime:
        raise ApiError(415, f'« {part["filename"]} » : formats acceptés PDF, JPEG ou PNG.')
    name = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', '_', Path(part['filename'] or 'fichier').name)[:120] or 'fichier'
    fid = uuid.uuid4().hex
    (DATA_DIR / 'fichiers' / fid).write_bytes(content)
    c.execute('INSERT INTO files(id, request_id, field, name, mime, size, uploaded_by, at) VALUES(?,?,?,?,?,?,?,?)',
              (fid, rid, field, name, mime, len(content), user_id, now_ms()))
    return name, fid


def create_request(user, payload, uploads):
    type_id = payload.get('type')
    raw = payload.get('data') or {}
    if type_id not in TYPES:
        raise ApiError(400, 'Type de document inconnu.')
    file_fields = {f['id'] for f in TYPES[type_id]['fields'] if f['type'] == 'file' and visible(f, raw)}
    # Convention : l'étudiant signe dans le formulaire (image PNG dessinée ou importée) ; à défaut, signature du profil.
    student_img, student_src = None, None
    if TYPES[type_id].get('student_sign'):
        if payload.get('signature'):
            student_img, student_src = check_signature_image(payload['signature']), 'signée lors de la saisie'
        elif user['signature']:
            student_img, student_src = json.loads(user['signature'])['img'], 'signature du profil'
        else:
            raise ApiError(400, 'Signez la convention : votre signature est obligatoire.')
    with tx() as c:
        stored = []
        names = {}
        for field, part in uploads.items():
            if field in file_fields:
                res = store_upload(c, part, user['id'], field)
                if res:
                    names[field] = res[0]
                    stored.append(res[1])
        data = validate_request_data(type_id, raw, names)
        now = now_ms()
        seq = int(meta_get('seq', '300')) + 1
        meta_set(c, 'seq', seq)
        rid = f'DEM-{datetime.fromtimestamp(now / 1000).year}-{seq:04d}'
        t = TYPES[type_id]
        c.execute('INSERT INTO requests(id, type, service, student_id, data, created_at, status) VALUES(?,?,?,?,?,?,?)',
                  (rid, type_id, t['service'], user['id'], json.dumps(data, ensure_ascii=False), now, 'soumise'))
        for fid in stored:
            c.execute('UPDATE files SET request_id = ? WHERE id = ?', (rid, fid))
        sla = sla_of(type_id, data)
        add_history(c, rid, 'soumise', now, user['name'], user['id'])
        row = lambda: c.execute('SELECT * FROM requests WHERE id = ?', (rid,)).fetchone()  # noqa: E731
        if is_instant(type_id, data):
            # Document pré-signé : généré, signé et délivré immédiatement, sans intervention d'un agent.
            at = now + 1000
            c.execute("UPDATE requests SET status='prete', closed_at=? WHERE id=?", (at, rid))
            sig = sign_request(c, row(), at, 'Délivrance automatique')
            add_history(c, rid, 'prete', at, 'Flux automatique', None,
                        f'Document pré-signé délivré automatiquement. {SIGNED_NOTE} par {sig["name"]} · code {sig["code"]}.')
            notify(c, rid, user['id'], 'prete', 'Document prêt', f'{t["label"]} : document signé disponible en téléchargement.', at)
        elif t.get('cosign'):
            # Convention : pré-signée par la direction, il ne manque que la signature de l'encadrant pédagogique.
            at = now + 1000
            c.execute("UPDATE requests SET status='a_signer' WHERE id=?", (rid,))
            sign_request(c, row(), at, 'Pré-signature automatique')
            add_history(c, rid, 'a_signer', at, 'Flux automatique', None,
                        f'Convention pré-signée par la direction. En attente de la signature de l’encadrant pédagogique ({data.get("encadrant", "")}).')
            if student_img:  # la convention porte aussi la signature de l'étudiant, apposée dès la saisie
                add_party_signature(c, row(), 'etudiant', user['name'], student_img)
                add_history(c, rid, None, at, user['name'], user['id'], f'Signée électroniquement par l’étudiant·e ({student_src}).', auto=True)
            notify(c, rid, user['id'], 'a_signer', 'Convention pré-signée',
                   'Convention de stage : pré-signée par la direction. Téléchargez-la depuis « Mes demandes » et envoyez-la à votre encadrant pédagogique.', at)
        else:
            add_history(c, rid, None, now + 1000, 'Flux automatique', None, f'Acheminée vers {SERVICES[t["service"]]} · délai cible {sla} j ouvrés', auto=True)
            extra = ' Votre carte étudiante provisoire est disponible dans « Mes demandes ».' if type_id == 'carte' else ''
            notify(c, rid, user['id'], 'soumise', 'Demande reçue',
                   f'{t["label"]} : transmise à {SERVICES[t["service"]]}. Disponibilité estimée le {fmt_date(add_business_days(now, sla))}.{extra}', now)
    return rid


def load_request(c, rid):
    r = c.execute('SELECT r.*, a.name AS a_name FROM requests r LEFT JOIN users a ON a.id = r.agent_id WHERE r.id = ?', (rid,)).fetchone()
    if not r:
        raise ApiError(404, 'Demande introuvable.')
    return r


def transition(user, rid, payload):
    status = payload.get('status')
    note = clean_text(payload.get('note'), 1000, 'Message')
    with tx() as c:
        r = load_request(c, rid)
        expected = payload.get('from')
        if expected and expected != r['status']:
            raise ApiError(409, 'Cette demande a été modifiée entre-temps. L’affichage a été actualisé.')
        if status not in TRANSITIONS.get(r['status'], set()):
            raise ApiError(409, 'Ce changement de statut n’est pas possible depuis « ' + r['status'] + ' ».')
        if status in ('info_requise', 'refusee') and not note:
            raise ApiError(400, 'Un message est obligatoire.')
        esign = needs_signature(r['type'], r['data'])
        if status == 'prete' and TYPES[r['type']].get('cosign'):
            raise ApiError(409, 'La convention est délivrée automatiquement dès que l’encadrant pédagogique l’a signée.')
        if status == 'prete' and r['status'] == 'en_cours' and esign:
            raise ApiError(409, 'Ce document doit d’abord être envoyé à la signature électronique.')
        if status == 'a_signer' and not esign:
            raise ApiError(409, 'La signature électronique n’a pas été demandée pour cette demande.')
        now = now_ms()
        agent_id = r['agent_id'] or user['id']
        agent_name = r['a_name'] or user['name']
        closed = now if status in CLOSED else None
        c.execute('UPDATE requests SET status=?, agent_id=?, closed_at=? WHERE id=?', (status, agent_id, closed, rid))
        if status == 'prete' and esign:
            sig = sign_request(c, r, now, user['name'])
            note = (note + ' ' if note else '') + f'{SIGNED_NOTE} par {sig["name"]} · code {sig["code"]}.'
        elif status == 'a_signer' and TYPES[r['type']].get('cosign'):
            sign_request(c, r, now, 'Pré-signature automatique')
            note = note or 'Convention pré-signée par la direction, en attente de la signature de l’encadrant pédagogique.'
        elif r['status'] == 'a_signer' and status == 'en_cours' and not note:
            note = 'Renvoyée en traitement avant signature.'
        add_history(c, rid, status, now, user['name'], user['id'], note)
        label = TYPES[r['type']]['label']
        title, body = {
            'en_cours': ('Prise en charge', f'{agent_name} ({SERVICES[r["service"]]}) traite votre demande : {label.lower()}.'),
            'a_signer': ('En attente de signature', f'{label} : pré-signée par la direction, en attente de la signature de votre encadrant pédagogique.' if TYPES[r['type']].get('cosign')
                         else f'{label} : document établi, en attente de la signature électronique de la direction.'),
            'info_requise': ('Information complémentaire requise', f'{label} : {note}'),
            'prete': ('Document prêt', f'{label} disponible. {note}'.strip()),
            'refusee': ('Demande refusée', f'{label} : {note}'),
        }[status]
        notify(c, rid, r['student_id'], status, title, body, now)


def remind(user, rid):
    with tx() as c:
        r = load_request(c, rid)
        if r['status'] != 'info_requise':
            raise ApiError(409, 'Aucun complément n’est attendu pour cette demande.')
        now = now_ms()
        if r['last_reminder_at'] and now - r['last_reminder_at'] < DAY:
            return False
        ask = c.execute("SELECT note FROM history WHERE request_id=? AND status='info_requise' ORDER BY at DESC, id DESC LIMIT 1", (rid,)).fetchone()
        note = ask['note'] if ask else ''
        c.execute('UPDATE requests SET last_reminder_at=? WHERE id=?', (now, rid))
        add_history(c, rid, None, now, user['name'], user['id'], 'Relance du complément : ' + note, auto=True)
        notify(c, rid, r['student_id'], 'info_requise', 'Rappel : votre réponse est attendue', note, now)
    return True


def transfer(user, rid, service):
    with tx() as c:
        r = load_request(c, rid)
        if r['status'] not in OPEN or service not in SERVICES or service == r['service']:
            raise ApiError(409, 'Transfert impossible pour cette demande.')
        now = now_ms()
        c.execute("UPDATE requests SET service=?, agent_id=NULL, status='soumise' WHERE id=?", (service, rid))
        add_history(c, rid, None, now, user['name'], user['id'], f'Transfert vers {SERVICES[service]}. Le délai initial est conservé.', auto=True)
        notify(c, rid, r['student_id'], 'soumise', 'Votre demande change de service', f'{TYPES[r["type"]]["label"]} : transmise à {SERVICES[service]}.', now)


def answer_info(user, rid, text, upload):
    text = clean_text(text, 2000, 'Réponse')
    if not text:
        raise ApiError(400, 'Merci de saisir une réponse.')
    with tx() as c:
        r = load_request(c, rid)
        if r['student_id'] != user['id']:
            raise ApiError(404, 'Demande introuvable.')
        if r['status'] != 'info_requise':
            raise ApiError(409, 'Aucun complément n’est attendu pour cette demande.')
        res = store_upload(c, upload, user['id'], 'complement', rid) if upload else None
        now = now_ms()
        add_history(c, rid, 'complement', now, user['name'], user['id'], text + (f' · Pièce jointe : {res[0]}' if res else ''))
        c.execute("UPDATE requests SET status='en_cours' WHERE id=?", (rid,))
        add_history(c, rid, None, now + 1000, 'Flux automatique', None,
                    'Complément reçu : demande renvoyée à ' + (r['a_name'] or SERVICES[r['service']]), auto=True)


def update_me(user, payload):
    with tx() as c:
        if isinstance(payload.get('read'), list):
            ids = [str(x) for x in payload['read']][:1000]
            if ids:
                c.execute(f'UPDATE notifications SET read=1 WHERE recipient_id=? AND id IN ({",".join("?" * len(ids))})', (user['id'], *ids))
        if isinstance(payload.get('prefs'), dict):
            prefs = json.loads(user['prefs'])
            for k in ('email', 'sms', 'push'):
                if k in payload['prefs']:
                    prefs[k] = bool(payload['prefs'][k])
            c.execute('UPDATE users SET prefs=? WHERE id=?', (json.dumps(prefs), user['id']))
        if 'signature' in payload:
            sig = payload['signature']
            if sig is None:
                c.execute('UPDATE users SET signature=NULL WHERE id=?', (user['id'],))
            elif isinstance(sig, dict):
                img = check_signature_image(sig.get('img'))
                source = sig.get('source') if sig.get('source') in ('dessin', 'scan') else 'dessin'
                c.execute('UPDATE users SET signature=? WHERE id=?', (json.dumps({'img': img, 'source': source, 'at': now_ms()}), user['id']))
            else:
                raise ApiError(400, 'Signature invalide.')
        if isinstance(payload.get('profile'), dict):
            p = payload['profile']
            tel = clean_text(p.get('tel'), 30, 'Téléphone')
            mail2 = clean_text(p.get('mail2'), 254, 'E-mail personnel')
            adr = clean_text(p.get('adr'), 240, 'Adresse postale')
            if tel and not re.match(r'^(?:\+\d{8,14}|0\d{9})$', re.sub(r'[\s.\-]', '', tel)):
                raise ApiError(400, 'Numéro de téléphone non reconnu.')
            if mail2 and not re.match(r'^[^\s@]+@[^\s@]+\.[^\s@]{2,}$', mail2):
                raise ApiError(400, 'Adresse e-mail personnelle invalide.')
            c.execute('UPDATE users SET profile=? WHERE id=?', (json.dumps({'tel': tel, 'mail2': mail2, 'adr': adr, 'at': now_ms()}, ensure_ascii=False), user['id']))


MAX_SIGNATURE = 300 * 1024


def check_signature_image(img):
    """Image de signature : PNG en data URL, 300 Ko et 2000 × 1000 px au plus."""
    prefix = 'data:image/png;base64,'
    if not isinstance(img, str) or not img.startswith(prefix) or len(img) > MAX_SIGNATURE * 4 // 3 + 64:
        raise ApiError(400, 'Signature : image PNG attendue (300 Ko maximum).')
    try:
        raw = base64.b64decode(img[len(prefix):], validate=True)
    except ValueError:
        raise ApiError(400, 'Signature : image illisible.')
    if not raw.startswith(b'\x89PNG\r\n\x1a\n') or raw[12:16] != b'IHDR':
        raise ApiError(400, 'Signature : image PNG attendue.')
    w, h = int.from_bytes(raw[16:20], 'big'), int.from_bytes(raw[20:24], 'big')
    if not (20 <= w <= 2000 and 10 <= h <= 1000):
        raise ApiError(400, 'Signature : dimensions non valides.')
    return prefix + base64.b64encode(raw).decode()


def add_party_signature(c, r, role, name, img):
    """Appose une signature manuscrite numérisée (encadrant ou étudiant) sur une demande."""
    try:
        cos = json.loads(r['cosign'] or '{}')
    except (TypeError, ValueError):
        cos = {}
    at = now_ms()
    cos[role] = {'name': name, 'img': img, 'at': at, 'code': party_code(r['id'], role, img, at)}
    c.execute('UPDATE requests SET cosign=? WHERE id=?', (json.dumps(cos, ensure_ascii=False), r['id']))
    return cos[role]


def student_sign(user, rid):
    """L'étudiant appose sa signature enregistrée sur un document qui la requiert (convention)."""
    if not user['signature']:
        raise ApiError(409, 'Enregistrez d’abord votre signature dans « Mon profil ».')
    with tx() as c:
        r = load_request(c, rid)
        if r['student_id'] != user['id']:
            raise ApiError(404, 'Demande introuvable.')
        if not TYPES[r['type']].get('student_sign'):
            raise ApiError(409, 'Ce document ne requiert pas votre signature.')
        if r['status'] == 'refusee':
            raise ApiError(409, 'Cette demande est clôturée.')
        if 'etudiant' in cosign_of(r):
            raise ApiError(409, 'Vous avez déjà signé ce document.')
        img = json.loads(user['signature'])['img']
        add_party_signature(c, r, 'etudiant', user['name'], img)
        add_history(c, rid, None, now_ms(), user['name'], user['id'], 'Signée électroniquement par l’étudiant·e.', auto=True)


def cosign_request(rid, token):
    """Demande visée par un lien de signature d'encadrant (jeton vérifié en temps constant)."""
    if not isinstance(token, str) or not re.fullmatch(r'[0-9a-f]{32}', token) or not re.fullmatch(r'[A-Z0-9\-]{1,30}', rid or ''):
        raise ApiError(404, 'Lien de signature invalide.')
    if not hmac.compare_digest(token, cosign_token(rid)):
        raise ApiError(404, 'Lien de signature invalide.')
    r = db().execute('SELECT * FROM requests WHERE id = ?', (rid,)).fetchone()
    if not r or not TYPES[r['type']].get('cosign'):
        raise ApiError(404, 'Lien de signature invalide.')
    return r


def cosign_summary(r):
    data = json.loads(r['data'])
    s = db().execute('SELECT name, programme FROM users WHERE id = ?', (r['student_id'],)).fetchone()
    enc = cosign_of(r).get('encadrant')
    return {'ref': r['id'], 'label': TYPES[r['type']]['label'], 'status': r['status'], 'student': s['name'], 'programme': s['programme'] or '',
            'organisme': data.get('organisme', ''), 'theme': data.get('theme', ''), 'debut': data.get('debut', ''), 'fin': data.get('fin', ''),
            'typeStage': data.get('type_stage', ''), 'encadrant': data.get('encadrant', ''),
            'signedAt': enc['at'] if enc else None, 'signedBy': enc['name'] if enc else None}


def cosign_submit(rid, payload):
    """L'encadrant pédagogique signe la convention : elle devient complète et est délivrée à l'étudiant."""
    r = cosign_request(rid, payload.get('t'))
    img = check_signature_image(payload.get('img'))
    if payload.get('accord') is not True:
        raise ApiError(400, 'Merci de confirmer votre accord.')
    with tx() as c:
        r = load_request(c, r['id'])
        if r['status'] != 'a_signer':
            raise ApiError(409, 'Cette convention n’attend plus de signature.')
        name = json.loads(r['data']).get('encadrant') or 'Encadrant pédagogique'
        add_party_signature(c, r, 'encadrant', name, img)
        now = now_ms()
        c.execute("UPDATE requests SET status='prete', closed_at=? WHERE id=?", (now, rid))
        add_history(c, rid, 'prete', now, name, None, f'Signée par l’encadrant pédagogique ({name}). Convention complète, {SIGNED_NOTE.lower()} par la direction.')
        notify(c, rid, r['student_id'], 'prete', 'Convention signée',
               f'Convention de stage : signée par votre encadrant pédagogique ({name}). Elle est disponible en téléchargement.', now)


def verify_public(ref, code):
    """Vérification publique d'un document via son QR code : authenticité et intégrité."""
    bad = {'valid': False}
    if not isinstance(ref, str) or not isinstance(code, str) or not re.fullmatch(r'[A-Z0-9\-]{1,30}', ref) or not re.fullmatch(r'[0-9A-F\-]{24}', code):
        return bad
    r = db().execute('SELECT r.*, u.name AS s_name, u.student_no AS s_no, u.programme AS s_prog FROM requests r JOIN users u ON u.id = r.student_id WHERE r.id = ?', (ref,)).fetchone()
    if not r:
        return bad
    no = r['s_no'] or ''
    base = {'ref': r['id'], 'label': TYPES[r['type']]['label'], 'holder': r['s_name'], 'programme': r['s_prog'] or '',
            'studentNo': (no[:3] + '•' * max(0, len(no) - 6) + no[-3:]) if len(no) > 6 else no}
    if r['type'] == 'carte' and hmac.compare_digest(code, card_code(r)):
        expires = r['created_at'] + CARD_DAYS * DAY
        valid = r['status'] in OPEN and now_ms() < expires
        return {**base, 'valid': valid, 'kind': 'carte', 'label': 'Carte étudiante provisoire', 'issuedAt': r['created_at'], 'expiresAt': expires,
                'reason': None if valid else ('Carte définitive délivrée : la carte provisoire n’est plus valable.' if r['status'] == 'prete' else 'Carte provisoire expirée ou annulée.')}
    if r['status'] != 'prete' or not documents.has_document(r['type'], json.loads(r['data'])):
        return bad
    sig = verify_signature(r)
    if sig and hmac.compare_digest(code, sig['code']):
        cos = cosign_of(r)
        return {**base, 'valid': True, 'kind': 'document', 'issuedAt': r['closed_at'], 'signedBy': sig['name'], 'signedTitle': sig['title'], 'signedAt': sig['at'],
                'cosigned': [{'role': {'encadrant': 'Encadrant pédagogique', 'etudiant': 'Étudiant·e'}[k], 'name': v['name'], 'at': v['at']} for k, v in cos.items()]}
    if not sig and hmac.compare_digest(code, doc_code(r)):
        return {**base, 'valid': True, 'kind': 'document', 'issuedAt': r['closed_at'], 'signedBy': None}
    return bad


# ── Sessions ───────────────────────────────────────────────────────────────
COOKIE = {'etudiant': 'ps_etudiant', 'agent': 'ps_agent'}
_attempts = {}


def new_session(user_id, espace, duration=SESSION_MS):
    token = secrets.token_urlsafe(32)
    with tx() as c:
        c.execute('DELETE FROM sessions WHERE expires < ?', (now_ms(),))
        c.execute('INSERT INTO sessions(token_hash, user_id, espace, expires) VALUES(?,?,?,?)',
                  (hashlib.sha256(token.encode()).hexdigest(), user_id, espace, now_ms() + duration))
    return token


def session_user(token, espace):
    if not token:
        return None
    row = db().execute('''SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id
                          WHERE s.token_hash = ? AND s.espace = ? AND s.expires > ? AND u.active = 1''',
                       (hashlib.sha256(token.encode()).hexdigest(), espace, now_ms())).fetchone()
    return row if row and row['role'] == espace else None


def throttled(key):
    now = time.time()
    hits = [t for t in _attempts.get(key, []) if now - t < 600]
    _attempts[key] = hits
    return len(hits) >= 5


# ── HTTP ───────────────────────────────────────────────────────────────────
PUBLIC_PAGES = {'index.html', 'connexion.html', 'signer.html', 'verifier.html'}
STUDENT_PAGES = {'nouvelle-demande.html', 'mes-demandes.html', 'notifications.html', 'profil.html'}
AGENT_PAGES = {'file-traitement.html', 'tableau-de-bord.html', 'statistiques.html'}
ASSETS = {'assets/portail.css', 'assets/portail.js', 'assets/signature.js', 'assets/logo-ensa-khouribga.png', 'assets/ensa-batiment.jpg',
          'assets/doc-entete.png', 'assets/doc-pied.png', 'assets/doc-logo-ensa.png', 'assets/doc-logo-usms.png',
          'assets/vendor/jspdf.umd.min.js', 'assets/vendor/html2canvas.min.js'}


def parse_multipart(content_type, body):
    msg = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
        b'Content-Type: ' + content_type.encode('latin-1') + b'\r\n\r\n' + body)
    if not msg.is_multipart():
        raise ApiError(400, 'Envoi de formulaire invalide.')
    fields, files = {}, {}
    for part in msg.iter_parts():
        name = part.get_param('name', header='content-disposition')
        if not name:
            continue
        filename = part.get_filename()
        payload = part.get_payload(decode=True) or b''
        if filename is not None:
            files[name] = {'filename': filename, 'content': payload}
        else:
            fields[name] = payload.decode('utf-8', 'replace')
    return fields, files


PUBLIC_POST = {'api/cosignature'}
DOC_CSP = "default-src 'none'; img-src 'self' data: blob:; style-src 'unsafe-inline'; script-src 'self' 'unsafe-inline'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'"
HOST_RE = re.compile(r'^[A-Za-z0-9.\-]+(:\d{1,5})?$|^\[[0-9a-fA-F:]+\](:\d{1,5})?$')


class Handler(http.server.BaseHTTPRequestHandler):
    server_version = 'PortailScolarite'
    sys_version = ''

    def log_message(self, fmt, *args):
        sys.stderr.write('%s %s\n' % (self.log_date_time_string(), fmt % args))

    # Réponses
    def send(self, status, body=b'', ctype='application/json; charset=utf-8', headers=None):
        self.send_response(status)
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(len(body)))
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'same-origin')
        self.send_header('X-Frame-Options', 'SAMEORIGIN')
        self.send_header('Cache-Control', 'no-store')
        for k, v in (headers or {}).items():
            if isinstance(v, list):
                for item in v:
                    self.send_header(k, item)
            else:
                self.send_header(k, v)
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def json(self, status, obj, headers=None):
        self.send(status, json.dumps(obj, ensure_ascii=False).encode(), headers=headers)

    def error(self, status, message):
        self.json(status, {'error': message})

    def cookies(self):
        out = {}
        for part in (self.headers.get('Cookie') or '').split(';'):
            if '=' in part:
                k, v = part.strip().split('=', 1)
                out[k] = v
        return out

    def user_for(self, espace):
        return session_user(self.cookies().get(COOKIE[espace]), espace)

    # Routage
    def do_HEAD(self):
        self.do_GET()

    def do_GET(self):
        try:
            url = urlparse(self.path)
            path = url.path.lstrip('/') or 'index.html'
            if path.startswith('api/'):
                return self.api('GET', path[4:], url)
            return self.static(path, url)
        except ApiError as e:
            self.error(e.status, e.message)
        except Exception:
            import traceback; traceback.print_exc()
            self.error(500, 'Erreur interne du serveur.')

    def do_POST(self):
        try:
            url = urlparse(self.path)
            path = url.path.lstrip('/')
            if not path.startswith('api/'):
                return self.error(404, 'Introuvable.')
            # Protection CSRF : en-tête personnalisé (impossible en cross-origin sans pré-vol) + Origin.
            origin = self.headers.get('Origin')
            host = self.headers.get('Host', '')
            if origin and urlparse(origin).netloc != host:
                return self.error(403, 'Origine refusée.')
            if self.headers.get('X-Espace') not in COOKIE and not (self.headers.get('X-Espace') == 'public' and path in PUBLIC_POST):
                return self.error(403, 'En-tête X-Espace manquant.')
            return self.api('POST', path[4:], url)
        except ApiError as e:
            self.error(e.status, e.message)
        except Exception:
            import traceback; traceback.print_exc()
            self.error(500, 'Erreur interne du serveur.')

    def read_body(self):
        length = int(self.headers.get('Content-Length') or 0)
        if length > MAX_BODY:
            raise ApiError(413, 'Envoi trop volumineux.')
        body = self.rfile.read(length) if length else b''
        ctype = self.headers.get('Content-Type', '')
        if ctype.startswith('multipart/form-data'):
            fields, files = parse_multipart(ctype, body)
            try:
                payload = json.loads(fields.get('payload') or '{}')
            except ValueError:
                raise ApiError(400, 'Données invalides.')
            return payload, files
        try:
            return (json.loads(body) if body else {}), {}
        except ValueError:
            raise ApiError(400, 'JSON invalide.')

    def static(self, path, url):
        if path in STUDENT_PAGES or path in AGENT_PAGES:
            espace = 'etudiant' if path in STUDENT_PAGES else 'agent'
            if not self.user_for(espace):
                target = 'connexion.html?espace=' + espace + '&suite=' + quote('/' + path + (('?' + url.query) if url.query else ''), safe='')
                return self.send(302, b'', headers={'Location': '/' + target})
        elif path not in PUBLIC_PAGES and path not in ASSETS:
            return self.send(404, 'Page introuvable.'.encode(), 'text/plain; charset=utf-8')
        file = ROOT / path
        if not file.is_file():
            return self.send(404, 'Page introuvable.'.encode(), 'text/plain; charset=utf-8')
        ctype = mimetypes.guess_type(file.name)[0] or 'application/octet-stream'
        if ctype.startswith('text/') or ctype.endswith('javascript'):
            ctype += '; charset=utf-8'
        self.send(200, file.read_bytes(), ctype, headers={
            'Content-Security-Policy': "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; object-src 'none'; base-uri 'none'; frame-ancestors 'self'; form-action 'self'"})

    def api(self, method, route, url):
        espace = self.headers.get('X-Espace') or parse_qs(url.query).get('espace', [''])[0]
        if route == 'session' and method == 'POST':
            return self.login()
        if route == 'logout' and method == 'POST':
            return self.logout()
        # Routes publiques : vérification d'un document, signature de l'encadrant (lien à jeton).
        q = {k: v[0] for k, v in parse_qs(url.query).items()}
        if route == 'verifier' and method == 'GET':
            return self.json(200, verify_public(q.get('ref'), q.get('c')))
        if route == 'cosignature' and method == 'GET':
            return self.json(200, cosign_summary(cosign_request(q.get('ref', ''), q.get('t'))))
        if route == 'cosignature/document' and method == 'GET':
            r = cosign_request(q.get('ref', ''), q.get('t'))
            return self.render_document(r, preview=r['status'] != 'prete')
        if route == 'cosignature' and method == 'POST':
            payload, _ = self.read_body()
            cosign_submit(payload.get('ref', ''), payload)
            return self.json(200, {'ok': True})
        if espace not in COOKIE:
            raise ApiError(400, 'Espace non précisé.')
        user = self.user_for(espace)
        if not user:
            raise ApiError(401, 'Session expirée : reconnectez-vous.')

        if method == 'GET' and route == 'state':
            body = json.dumps(state_for(user), ensure_ascii=False).encode()
            etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
            if self.headers.get('If-None-Match') == etag:
                return self.send(304, headers={'ETag': etag})
            return self.send(200, body, headers={'ETag': etag})

        m = re.fullmatch(r'fichiers/([0-9a-f]{32})', route)
        if method == 'GET' and m:
            return self.download(user, m.group(1))

        m = re.fullmatch(r'demandes/([A-Z0-9\-]{1,30})/document', route)
        if method == 'GET' and m:
            return self.document(user, m.group(1))

        m = re.fullmatch(r'demandes/([A-Z0-9\-]{1,30})/carte-provisoire', route)
        if method == 'GET' and m:
            return self.temp_card(user, m.group(1))

        if method != 'POST':
            raise ApiError(404, 'Introuvable.')
        payload, files = self.read_body()
        result = None
        if route == 'demandes' and user['role'] == 'etudiant':
            result = {'id': create_request(user, payload, files)}
        elif (m := re.fullmatch(r'demandes/([A-Z0-9\-]{1,30})/(\w+)', route)):
            rid, action = m.groups()
            if action == 'complement' and user['role'] == 'etudiant':
                answer_info(user, rid, payload.get('text'), files.get('fichier'))
            elif action == 'signer' and user['role'] == 'etudiant':
                student_sign(user, rid)
            elif user['role'] != 'agent':
                raise ApiError(403, 'Action réservée aux agents de la scolarité.')
            elif action == 'statut':
                transition(user, rid, payload)
            elif action == 'relance':
                result = {'ok': remind(user, rid)}
            elif action == 'transfert':
                transfer(user, rid, payload.get('service'))
            else:
                raise ApiError(404, 'Action inconnue.')
        elif route == 'moi' and user['role'] == 'etudiant':
            update_me(user, payload)
        elif route == 'demo/reinitialiser':
            if user['role'] != 'agent':
                raise ApiError(403, 'Réservé aux agents de la scolarité.')
            if meta_get('demo') != '1':
                raise ApiError(403, 'La réinitialisation est désactivée sur cette installation.')
            with tx() as c:
                seed_requests(c)
        else:
            raise ApiError(403 if route in ('demandes', 'moi') else 404, 'Action non autorisée.')
        fresh = db().execute('SELECT * FROM users WHERE id = ?', (user['id'],)).fetchone()
        self.json(200, {'result': result, 'state': state_for(fresh)})

    def document(self, user, rid):
        """Document officiel (HTML A4 imprimable) : agent à tout moment (aperçu), étudiant une fois la demande prête."""
        r = db().execute('SELECT * FROM requests WHERE id = ?', (rid,)).fetchone()
        if not r or (user['role'] != 'agent' and r['student_id'] != user['id']):
            raise ApiError(404, 'Demande introuvable.')
        data = json.loads(r['data'])
        if r['type'] not in documents.DOC_TYPES:
            raise ApiError(404, 'Aucun document généré pour ce type de demande.')
        presigned = r['status'] == 'a_signer' and TYPES[r['type']].get('cosign')  # convention pré-signée : consultable
        if user['role'] != 'agent' and not presigned and (r['status'] != 'prete' or not documents.has_document(r['type'], data)):
            raise ApiError(403, 'Le document n’est pas encore disponible.')
        self.render_document(r, preview=r['status'] != 'prete')

    def base_url(self):
        if getattr(self.server, 'public_url', None):
            return self.server.public_url
        host = self.headers.get('Host') or ''
        if not HOST_RE.match(host):
            host = '%s:%s' % self.server.server_address[:2]
        return ('https' if self.server.secure_cookies else 'http') + '://' + host

    def verify_url(self, rid, code):
        return self.base_url() + '/verifier.html?ref=' + quote(rid) + '&c=' + code

    def render_document(self, r, preview):
        """Document officiel : aperçu filigrané, ou document délivré avec signatures et QR code de vérification."""
        data = json.loads(r['data'])
        student = db().execute('SELECT * FROM users WHERE id = ?', (r['student_id'],)).fetchone()
        # Convention en attente de l'encadrant : déjà pré-signée par la direction, sans QR tant qu'elle n'est pas complète.
        pending = preview and r['status'] == 'a_signer' and bool(TYPES[r['type']].get('cosign'))
        sig = verify_signature(r) if (not preview or pending) else None
        verify = None
        if not preview:
            code = verification_code(r)
            url = self.verify_url(r['id'], code)
            verify = {'code': code, 'url': url, 'qr': qr.svg(url)}
        req = {'id': r['id'], 'type': r['type'], 'data': data, 'status': r['status'], 'closed_at': r['closed_at'],
               'signature': sig, 'cosign': cosign_of(r), 'verify': verify}
        body = documents.render(req, student, draft=preview and not pending, pending=pending).encode()
        self.send(200, body, 'text/html; charset=utf-8', headers={'Cache-Control': 'no-store', 'Content-Security-Policy': DOC_CSP})

    def temp_card(self, user, rid):
        """Carte étudiante provisoire, valable tant que le duplicata est en préparation (30 jours au plus)."""
        r = db().execute('SELECT * FROM requests WHERE id = ?', (rid,)).fetchone()
        if not r or (user['role'] != 'agent' and r['student_id'] != user['id']) or r['type'] != 'carte':
            raise ApiError(404, 'Demande introuvable.')
        expires = r['created_at'] + CARD_DAYS * DAY
        if r['status'] not in OPEN or now_ms() >= expires:
            raise ApiError(410, 'La carte provisoire n’est plus valable : votre carte définitive est prête ou la demande est clôturée.')
        student = db().execute('SELECT * FROM users WHERE id = ?', (r['student_id'],)).fetchone()
        photo = None
        f = db().execute("SELECT id, mime FROM files WHERE request_id = ? AND field = 'photo' AND mime IN ('image/png', 'image/jpeg') ORDER BY at DESC LIMIT 1", (rid,)).fetchone()
        if f and (DATA_DIR / 'fichiers' / f['id']).is_file():
            photo = f'data:{f["mime"]};base64,' + base64.b64encode((DATA_DIR / 'fichiers' / f['id']).read_bytes()).decode()
        code = card_code(r)
        url = self.verify_url(r['id'], code)
        body = documents.carte_provisoire({'id': r['id'], 'created_at': r['created_at'], 'expires': expires, 'annee': ANNEES[0]},
                                          student, photo, {'code': code, 'url': url, 'qr': qr.svg(url)}).encode()
        self.send(200, body, 'text/html; charset=utf-8', headers={'Cache-Control': 'no-store', 'Content-Security-Policy': DOC_CSP})

    def download(self, user, fid):
        f = db().execute('SELECT f.*, r.student_id FROM files f JOIN requests r ON r.id = f.request_id WHERE f.id = ?', (fid,)).fetchone()
        if not f or (user['role'] != 'agent' and f['student_id'] != user['id']):
            raise ApiError(404, 'Fichier introuvable.')
        path = DATA_DIR / 'fichiers' / fid
        if not path.is_file():
            raise ApiError(404, 'Fichier introuvable.')
        self.send(200, path.read_bytes(), f['mime'], headers={
            'Content-Disposition': "attachment; filename*=UTF-8''" + quote(f['name']),
            'Content-Security-Policy': "default-src 'none'; sandbox"})

    def login(self):
        payload, _ = self.read_body()
        email_ = clean_text(payload.get('email'), 254, 'E-mail').lower()
        password = payload.get('password') if isinstance(payload.get('password'), str) else ''
        espace = payload.get('espace')
        if espace not in COOKIE:
            raise ApiError(400, 'Espace inconnu.')
        key = self.client_address[0] + '|' + email_
        if throttled(key):
            raise ApiError(429, 'Trop de tentatives. Réessayez dans quelques minutes.')
        user = db().execute('SELECT * FROM users WHERE email = ? AND active = 1', (email_,)).fetchone()
        if not check_password(password[:200], user['password'] if user else None):
            _attempts.setdefault(key, []).append(time.time())
            raise ApiError(401, 'Adresse e-mail ou mot de passe incorrect.')
        if user['role'] != espace:
            raise ApiError(403, 'Ce compte donne accès à ' + ('l’espace étudiant.' if user['role'] == 'etudiant' else 'l’espace scolarité (back-office).'))
        _attempts.pop(key, None)
        # « Se souvenir de moi » : 30 jours ; sinon cookie de session (8 h maximum côté serveur).
        remember = payload.get('remember') is True
        token = new_session(user['id'], espace, REMEMBER_MS if remember else SESSION_MS)
        cookie = f'{COOKIE[espace]}={token}; Path=/; HttpOnly; SameSite=Strict' + (f'; Max-Age={REMEMBER_MS // 1000}' if remember else '')
        if self.server.secure_cookies:
            cookie += '; Secure'
        self.json(200, {'ok': True}, headers={'Set-Cookie': cookie})

    def logout(self):
        espace = self.headers.get('X-Espace')
        if espace in COOKIE:
            token = self.cookies().get(COOKIE[espace])
            if token:
                with tx() as c:
                    c.execute('DELETE FROM sessions WHERE token_hash = ?', (hashlib.sha256(token.encode()).hexdigest(),))
        self.json(200, {'ok': True}, headers={'Set-Cookie': f'{COOKIE.get(espace, "ps_x")}=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0'})


# ── Ligne de commande ──────────────────────────────────────────────────────
def main(argv=None):
    p = argparse.ArgumentParser(description='Portail Scolarité — serveur')
    p.add_argument('--host', default='127.0.0.1')
    p.add_argument('--port', type=int, default=8766)
    p.add_argument('--sans-demo', action='store_true', help='premier démarrage sans comptes ni données de démonstration')
    p.add_argument('--cookies-secure', action='store_true', help='à activer derrière un proxy HTTPS')
    p.add_argument('--url-publique', help='adresse officielle du portail encodée dans les QR codes (ex. https://portail.ensak.ac.ma)')
    sub = p.add_subparsers(dest='cmd')
    a = sub.add_parser('compte', help='créer ou modifier un compte')
    a.add_argument('--email', required=True); a.add_argument('--nom', required=True)
    a.add_argument('--role', choices=['etudiant', 'agent'], required=True)
    a.add_argument('--numero', help='numéro étudiant'); a.add_argument('--formation')
    a.add_argument('--service', choices=list(SERVICES))
    a.add_argument('--civilite', choices=['Monsieur', 'Madame', 'Mademoiselle']); a.add_argument('--prenom'); a.add_argument('--nom-famille')
    a.add_argument('--cin', help='numéro de la carte d’identité nationale'); a.add_argument('--naissance', help='AAAA-MM-JJ'); a.add_argument('--lieu', help='lieu de naissance')
    m = sub.add_parser('mot-de-passe', help='définir un nouveau mot de passe')
    m.add_argument('--email', required=True)
    d = sub.add_parser('desactiver', help='désactiver un compte et fermer ses sessions')
    d.add_argument('--email', required=True)
    sub.add_parser('reinitialiser', help='remplacer les demandes par les données de démonstration')
    args = p.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding='utf-8', errors='replace')
        except (AttributeError, ValueError):
            pass

    import getpass
    if args.cmd in ('compte', 'mot-de-passe'):
        initialise(demo=not args.sans_demo)
        if args.cmd == 'compte':
            if not EMAIL_RE.match(args.email) or not NAME_RE.match(args.nom):
                sys.exit('E-mail ou nom invalide (caractères < > & " \' interdits).')
            if args.role == 'etudiant' and not args.numero:
                sys.exit('--numero est obligatoire pour un compte étudiant.')
        pw = getpass.getpass('Mot de passe (12 caractères minimum) : ')
        if len(pw) < 12 or pw != getpass.getpass('Confirmation : '):
            sys.exit('Mot de passe trop court ou confirmation différente.')
        with tx() as c:
            if args.cmd == 'compte':
                civil = {k: v for k, v in dict(civilite=args.civilite, prenom=args.prenom, nom=args.nom_famille, cin=args.cin,
                                               naissance=args.naissance, lieu=args.lieu).items() if v} if args.role == 'etudiant' else None
                upsert_user(c, args.email.lower(), args.nom, args.role, pw, args.numero if args.role == 'etudiant' else None,
                            args.formation, args.service if args.role == 'agent' else None, civil or None)
            else:
                row = c.execute('SELECT id FROM users WHERE email = ?', (args.email,)).fetchone()
                if not row:
                    sys.exit('Compte introuvable.')
                c.execute('UPDATE users SET password = ? WHERE id = ?', (hash_password(pw), row['id']))
                c.execute('DELETE FROM sessions WHERE user_id = ?', (row['id'],))
        print('Compte enregistré.')
        return
    if args.cmd == 'desactiver':
        with tx() as c:
            row = c.execute('SELECT id FROM users WHERE email = ?', (args.email,)).fetchone()
            if not row:
                sys.exit('Compte introuvable.')
            c.execute('UPDATE users SET active = 0 WHERE id = ?', (row['id'],))
            c.execute('DELETE FROM sessions WHERE user_id = ?', (row['id'],))
        print('Compte désactivé.')
        return
    if args.cmd == 'reinitialiser':
        initialise(demo=True)
        with tx() as c:
            seed_requests(c)
        print('Données de démonstration recréées.')
        return

    lines = initialise(demo=not args.sans_demo)
    backfill_signatures()
    if lines:
        print(f'Premier démarrage — comptes de démonstration (aussi dans {DATA_DIR / "comptes-demo.txt"}) :')
        print('\n'.join('  ' + l for l in lines))
    srv = http.server.ThreadingHTTPServer((args.host, args.port), Handler)
    srv.secure_cookies = args.cookies_secure
    srv.public_url = (args.url_publique or '').rstrip('/') or None
    print(f'Portail Scolarité prêt : http://{"127.0.0.1" if args.host in ("0.0.0.0", "") else args.host}:{args.port}', flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
