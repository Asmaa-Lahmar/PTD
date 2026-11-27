"""Documents administratifs de l'ENSA Khouribga, générés à partir d'une demande.

Chaque document est une page HTML au format A4, fidèle aux modèles papier de l'école
(attestation de scolarité, convention de stage, lettre de recommandation de stage).
Le navigateur l'imprime ou l'enregistre en PDF (Ctrl+P). Une fois la demande « prête »,
le document porte la signature électronique de l'administration (cachet, signataire,
horodatage et code de vérification) ; avant cela il n'est qu'un aperçu non signé.
"""
from __future__ import annotations

import json
from datetime import date, datetime
from html import escape

# ── Paramètres de l'établissement (à tenir à jour) ─────────────────────────
VILLE = 'Khouribga'
# Bloc de signature : mention, qualité et nom du signataire.
SIGNATAIRE = ('P. Le Directeur et P.O', 'Le Directeur Adjoint', 'Youssef EL HADFI')
ADRESSE = ('ENSA, Bd Béni Amir, BP 77', 'Khouribga-25000 Maroc', 'Tel :0523492335 FAX : 0523492339')

DOC_TYPES = ('attestation', 'convention', 'recommandation')
STAGE_TYPES = ['Stage d’observation', 'Stage technique', 'Stage d’ingénieur adjoint', 'Projet de fin d’études']
OBJECTIFS = {
    'Stage d’observation': "dont l'objectif est de découvrir le milieu professionnel, l'organisation et le fonctionnement de l'entreprise.",
    'Stage technique': "dont l'objectif est de mettre en pratique les connaissances scientifiques et techniques acquises dans un contexte professionnel.",
    'Stage d’ingénieur adjoint': "dont l'objectif est de réaliser un projet complet en situation professionnelle d'ingénieur avec l'appui des compétences et des ressources de la filière.",
    'Projet de fin d’études': "dont l'objectif est de réaliser un projet de fin d'études complet en situation professionnelle d'ingénieur avec l'appui des compétences et des ressources de la filière.",
}
MOIS = ['janvier', 'février', 'mars', 'avril', 'mai', 'juin', 'juillet', 'août', 'septembre', 'octobre', 'novembre', 'décembre']


def has_document(type_id, data):
    """Le type produit-il un document téléchargeable ? (attestation papier : retrait au guichet)."""
    return type_id in DOC_TYPES and not (type_id == 'attestation' and data.get('format') == 'Papier')


# ── Mise en forme ──────────────────────────────────────────────────────────
def e(v):
    return escape(str(v), quote=True)


def blank(v, width=180):
    return e(v) if v else f'<span class="blank" style="width:{width}px"></span>'


def ordinal(n, cap=True):
    s = '1ère' if n == 1 else f'{n}ème'
    return s if cap else s.lower()


def d_long(iso):
    try:
        d = date.fromisoformat(iso)
    except (TypeError, ValueError):
        return ''
    return f'{d.day} {MOIS[d.month - 1]} {d.year}'


def d_short(value):
    if isinstance(value, (int, float)):
        value = datetime.fromtimestamp(value / 1000).date()
    elif isinstance(value, str):
        try:
            value = date.fromisoformat(value)
        except ValueError:
            return ''
    return value.strftime('%d/%m/%Y') if value else ''


def duree(debut, fin):
    try:
        days = (date.fromisoformat(fin) - date.fromisoformat(debut)).days + 1
    except (TypeError, ValueError):
        return ''
    months = round(days / 30.4)
    if months >= 1:
        return f'{months} mois'
    weeks = max(1, round(days / 7))
    return f'{weeks} semaine' + ('s' if weeks > 1 else '')


def parse_programme(prog):
    """« Génie Informatique — 2e année » → cycle, filière, année."""
    prog = prog or ''
    head, _, tail = prog.partition(' — ')
    digits = [int(ch) for ch in tail if ch.isdigit()]
    n = digits[0] if digits else None
    if head.startswith('Années Préparatoires'):
        return {'cycle': 'prepa', 'filiere': 'Cycle Préparatoire Intégré', 'n': n}
    if head.startswith('Master'):
        return {'cycle': 'master', 'filiere': head, 'n': n}
    return {'cycle': 'ingenieur', 'filiere': head or prog, 'n': n}


def niveau(p):
    if not p['n']:
        return ''
    return ordinal(p['n']) + {'prepa': ' Année Cycle Préparatoire Intégré', 'master': ' Année Master', 'ingenieur': " Année Cycle d'Ingénieur"}[p['cycle']]


def identite(student):
    civil = {}
    try:
        civil = json.loads(student['etat_civil'] or '{}')
    except (KeyError, IndexError, TypeError, ValueError):
        pass
    name = student['name'] or ''
    prenom, nom = civil.get('prenom'), civil.get('nom')
    if not (prenom and nom):
        first, _, rest = name.partition(' ')
        prenom, nom = first, rest or first
    civ = civil.get('civilite') or ''
    fem = None if not civ else civ != 'Monsieur'
    return {
        'civ': civ, 'fem': fem, 'prenom': prenom, 'nom': nom,
        'cin': civil.get('cin') or '', 'naissance': civil.get('naissance') or '', 'lieu': civil.get('lieu') or '',
        'abbr': {'Monsieur': 'M.', 'Madame': 'Mme', 'Mademoiselle': 'Mlle.'}.get(civ, ''),
    }


def accord(fem, masc, femi):
    return masc + '(' + femi[len(masc):] + ')' if fem is None else (femi if fem else masc)


# ── Gabarit commun ─────────────────────────────────────────────────────────
CSS = '''
@page { size: A4; margin: 0; }
* { box-sizing: border-box; }
html { background: #e9e9ec; }
body { margin: 0; color: #111; -webkit-print-color-adjust: exact; print-color-adjust: exact; }
.bar { position: sticky; top: 0; z-index: 5; display: flex; gap: 12px; align-items: center; justify-content: center; flex-wrap: wrap;
       padding: 10px 16px; background: #1d2433; color: #fff; font: 14px/1.4 system-ui, sans-serif; }
.bar button { font: 600 14px system-ui, sans-serif; padding: 8px 16px; border: 0; border-radius: 6px; background: #fff; color: #1d2433; cursor: pointer; }
.bar .warn { color: #ffd479; }
.page { position: relative; width: 210mm; height: 297mm; margin: 12px auto; background: #fff; overflow: hidden;
        box-shadow: 0 2px 12px rgba(0,0,0,.18); page-break-after: always; break-after: page; }
.page:last-child { page-break-after: auto; break-after: auto; }
.draft::after { content: "APERÇU — NON SIGNÉ"; position: absolute; top: 45%; left: 50%; transform: translate(-50%, -50%) rotate(-30deg);
        font: 700 64px Arial, sans-serif; color: rgba(200, 30, 30, .12); white-space: nowrap; pointer-events: none; }
.blank { display: inline-block; border-bottom: 1px dotted #888; height: 1em; vertical-align: baseline; }
.sigblk { position: relative; display: inline-block; text-align: center; line-height: 1.5; }
.sigblk .space { height: 13mm; }
.stamp-zone { position: absolute; right: 100%; top: -2mm; margin-right: 4mm; width: 32mm; height: 32mm; border: 1px dashed #bbb; border-radius: 50%;
        color: #aaa; font: 9px Arial, sans-serif; display: flex; align-items: center; justify-content: center; text-align: center; }
.bar button.alt { background: transparent; color: #fff; box-shadow: inset 0 0 0 1.5px rgba(255,255,255,.7); }
.bar button:disabled { opacity: .6; cursor: progress; }
/* Signature électronique */
.esig { position: relative; display: inline-block; text-align: center; line-height: 1.5; }
.esig .ink { position: relative; height: 15mm; margin: 1mm 0 0; }
.esig .ink svg.scribble { position: absolute; left: 50%; top: 0; transform: translateX(-50%); width: 44mm; height: 15mm; }
.esig .seal { position: absolute; right: 100%; top: -3mm; margin-right: 2mm; width: 30mm; height: 30mm; opacity: .85; }
@media print { html { background: #fff; } .bar { display: none; } .page { margin: 0; box-shadow: none; } .stamp-zone { border-color: transparent; color: transparent; } }
.exporting .stamp-zone { border-color: transparent; color: transparent; }
'''

# Téléchargement direct en PDF (facultatif) : chaque page A4 est rendue en image (html2canvas)
# puis assemblée dans un fichier PDF (jsPDF). Bibliothèques servies localement depuis assets/vendor.
PDF_SCRIPT = '''
(function () {
  var btn = document.getElementById('pdf');
  function load(src) { return new Promise(function (ok, ko) { var s = document.createElement('script'); s.src = src; s.onload = ok; s.onerror = ko; document.head.appendChild(s); }); }
  function ready() { return window.jspdf && window.html2canvas ? Promise.resolve()
    : Promise.all([load('/assets/vendor/jspdf.umd.min.js'), load('/assets/vendor/html2canvas.min.js')]); }
  function download() {
    var label = btn.textContent; btn.disabled = true; btn.textContent = 'Préparation du PDF…';
    document.documentElement.classList.add('exporting');
    ready().then(function () {
      var pdf = new window.jspdf.jsPDF({ unit: 'mm', format: 'a4', compress: true });
      var pages = Array.prototype.slice.call(document.querySelectorAll('.page'));
      return pages.reduce(function (chain, page, i) {
        return chain.then(function () {
          return window.html2canvas(page, { scale: 2, backgroundColor: '#ffffff', logging: false }).then(function (canvas) {
            if (i) pdf.addPage();
            pdf.addImage(canvas.toDataURL('image/jpeg', 0.92), 'JPEG', 0, 0, 210, 297);
          });
        });
      }, Promise.resolve()).then(function () { pdf.save(btn.dataset.file); });
    }).catch(function () {
      alert('Le PDF n’a pas pu être généré. Utilisez « Imprimer / Enregistrer en PDF ».');
    }).then(function () {
      document.documentElement.classList.remove('exporting'); btn.disabled = false; btn.textContent = label;
    });
  }
  btn.addEventListener('click', download);
  if (/[?&]telecharger=1/.test(location.search)) window.addEventListener('load', download);
})();
'''


def file_name(title, ref):
    table = str.maketrans('àâäéèêëîïôöùûüçÀÂÉÈÊÎÔÙÛÇ’\'', 'aaaeeeeiioouuucAAEEEIOUUC--')
    base = '-'.join(w for w in title.translate(table).replace('-', ' ').split())
    return f'{base}-{ref}.pdf'


def wrap(title, pages_html, draft, ref, sig=None):
    if draft:
        note = '<span class="warn">Aperçu non signé : la signature électronique est apposée quand la demande passe à « prête ».</span>'
    elif sig:
        note = f'<span>✔ Signé électroniquement par {e(sig["name"])} le {e(sig_when(sig))} · code {e(sig["code"])}</span>'
    else:
        note = '<span>À imprimer puis à faire revêtir du cachet et de la signature de l’administration.</span>'
    return f'''<!doctype html>
<html lang="fr"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{e(title)} · {e(ref)}</title><style>{CSS}{EXTRA_CSS}</style></head>
<body><div class="bar">{note}<button type="button" id="pdf" data-file="{e(file_name(title, ref))}">Télécharger le PDF</button>
<button type="button" class="alt" onclick="window.print()">Imprimer</button></div>
{pages_html}<script>{PDF_SCRIPT}</script></body></html>'''


EXTRA_CSS = '''
/* Attestation de scolarité (modèle Service des Affaires Estudiantines) */
.att { display: flex; flex-direction: column; font-family: Arial, Helvetica, sans-serif; font-size: 11.5pt; padding: 12mm 16mm 14mm; }
.att-head { display: grid; grid-template-columns: auto 1fr auto; gap: 4mm; align-items: start; white-space: nowrap; }
.att-head .fr { font-size: 10pt; line-height: 1.35; }
.att-head .fr .svc { display: inline-block; margin-top: 4mm; padding-bottom: 1mm; border-bottom: 1.5px solid #111; font-size: 10.5pt; }
.att-head .ar { direction: rtl; text-align: right; font-size: 10.5pt; line-height: 1.5; font-family: "Traditional Arabic", "Arial", sans-serif; }
.att-head .ar .svc { display: inline-block; margin-top: 2mm; border-bottom: 1.5px solid #111; font-weight: 700; }
.att-head img { width: 44mm; justify-self: center; }
.att h1 { text-align: center; font-size: 16pt; letter-spacing: .02em; margin: 14mm 0 10mm; }
.att p { margin: 0 0 5.5mm 4mm; line-height: 1.35; }
.att .val { font-weight: 700; display: inline-block; margin-left: 8mm; }
.att .lbl { text-decoration: underline; }
.att .sign { display: grid; grid-template-columns: 1fr 1fr; margin-top: 6mm; }
.att .sign .who { padding-left: 36mm; font-weight: 700; }
.att .sign .fait { line-height: 2; }
.att .num { text-align: right; margin: 4mm 0 2mm; font-size: 11pt; }
.att-foot { margin-top: auto; font-size: 11pt; }
.att-foot .addr { display: grid; grid-template-columns: 24mm 1fr auto; border-top: 1.5px solid #111; border-bottom: 1.5px solid #111; padding: 2mm 0; line-height: 1.5; }
.att-foot .addr u { font-weight: 400; }
.att-foot .mention { text-align: center; margin-top: 3mm; line-height: 1.4; }

/* Lettres sur papier à en-tête (recommandation, convention) */
.lh { font-family: "Times New Roman", Times, serif; font-size: 12pt; padding: 10mm 18mm 0; }
.lh .entete { display: block; width: 100%; }
.lh .pied { position: absolute; left: 14mm; right: 14mm; bottom: 8mm; width: calc(100% - 28mm); }
.lh .date { text-align: right; margin: 8mm 0 6mm; }
.reco .dest { text-align: center; font-weight: 700; font-size: 13.5pt; line-height: 1.45; margin: 0 0 8mm; }
.reco .objet { font-weight: 700; margin: 0 0 8mm; }
.reco p { text-align: justify; line-height: 1.42; margin: 0 0 4mm; text-indent: 8mm; }
.reco p.salut { text-indent: 0; margin: 0 0 6mm 4mm; }
.reco .sign { margin: 6mm 12mm 0 auto; width: 70mm; text-align: center; }
.conv { font-size: 11.5pt; }
.conv .date { margin: 4mm 0 2mm; }
.conv h1 { text-align: center; font-size: 15pt; margin: 0 0 4mm; }
.conv h2 { color: #2e74b5; font-size: 12pt; margin: 4mm 0 1mm; }
.conv p { margin: 0; line-height: 1.32; text-align: justify; }
.conv .gap { height: 3mm; }
.conv .sig { display: grid; grid-template-columns: 1fr 1fr; text-align: center; row-gap: 22mm; margin-top: 6mm; }
.conv .sig b { display: block; margin-bottom: 4mm; }
.conv .lu { text-align: center; font-weight: 700; margin-top: 8mm; }
.conv .sig.signed { row-gap: 8mm; margin-top: 3mm; }
.conv .sig .esig { display: block; font-weight: 400; font-size: 10.5pt; line-height: 1.3; }
.conv .sig .esig .ink { height: 11mm; margin: 0; }
.conv .sig .esig .ink svg.scribble { width: 34mm; height: 11mm; }
.conv .sig .esig .seal { right: auto; left: 50%; top: -1mm; margin: 0; transform: translateX(-140%); width: 22mm; height: 22mm; }
'''


def sig_when(sig):
    d = datetime.fromtimestamp(sig['at'] / 1000)
    return d.strftime('%d/%m/%Y à %H:%M')


# Cachet rond de l'école (vectoriel) et paraphe manuscrit, apposés avec la signature électronique.
SEAL_SVG = '''<svg class="seal" viewBox="0 0 120 120" aria-hidden="true"><defs><path id="sealc" d="M60 60m-44 0a44 44 0 1 1 88 0a44 44 0 1 1-88 0"/></defs>
<g fill="none" stroke="#1f5fa8"><circle cx="60" cy="60" r="56" stroke-width="2.4"/><circle cx="60" cy="60" r="36" stroke-width="1.2"/></g>
<text font-family="Arial" font-size="9.2" font-weight="700" fill="#1f5fa8" letter-spacing="1"><textPath href="#sealc">ECOLE NATIONALE DES SCIENCES APPLIQUEES • KHOURIBGA •</textPath></text>
<text x="60" y="56" text-anchor="middle" font-family="Arial" font-size="15" font-weight="700" fill="#1f5fa8">ENSA</text>
<text x="60" y="71" text-anchor="middle" font-family="Arial" font-size="7.5" fill="#1f5fa8">Direction</text></svg>'''
SCRIBBLE_SVG = '''<svg class="scribble" viewBox="0 0 170 56" aria-hidden="true"><path fill="none" stroke="#1b2f6b" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"
d="M8 40c10-22 18-30 22-26s-8 30-4 30 14-30 20-30-4 26 2 26 10-18 16-18-2 14 4 14 8-10 14-10 0 8 6 8c8 0 14-22 22-22s-6 30 2 30c10 0 18-14 30-16M30 46c30-4 80-8 130-14"/></svg>'''


def signature_block(sig=None, compact=False):
    a, b, c = (e(x) for x in SIGNATAIRE)
    if sig and compact:  # cellule de la convention : la qualité figure déjà en titre
        return (f'<div class="esig">{SEAL_SVG}<div class="ink">{SCRIBBLE_SVG}</div>{e(sig["name"])}</div>')
    if not sig:
        return f'<div class="sigblk"><span class="stamp-zone">Cachet de l’école</span>{a}<br>{b}<div class="space"></div>{c}</div>'
    return (f'<div class="esig">{SEAL_SVG}{a}<br>{b}<div class="ink">{SCRIBBLE_SVG}</div>{e(sig["name"])}</div>')


# ── Attestation de scolarité ───────────────────────────────────────────────
def attestation(req, student, doc_ts, draft, sig=None):
    i, p = identite(student), parse_programme(student['programme'])
    data = req['data']
    fem = i['fem']
    annee = (data.get('annee') or '').replace('-', '/')
    naissance = d_long(i['naissance'])
    lieu = i['lieu'].upper()
    lieu_txt = f'{e(lieu)} ( MAROC )' if lieu and '(' not in lieu else e(lieu)
    annee_txt = (ordinal(p['n'], cap=False) + ' année ' + p['filiere']) if p['n'] else ''
    nom_complet = f'{i["nom"].upper()}  {i["prenom"].upper()}'
    page = f'''
<section class="page att{' draft' if draft else ''}">
  <div class="att-head">
    <div class="fr"><b>ROYAUME DU MAROC</b><br>Université Sultan Moulay Slimane Béni Mellal<br>Ecole Nationale des Sciences Appliquées<br>Khouribga<br><span class="svc">Service des Affaires Estudiantines</span></div>
    <img src="/assets/doc-logo-ensa.png" alt="ENSA Khouribga">
    <div class="ar">المملكة المغربية<br>جامعة السلطان مولاي سليمان بني ملال<br>المدرسة الوطنية للعلوم التطبيقية بخريبكة<br><span class="svc">مصلحة الشؤون الطلابية</span></div>
  </div>
  <h1>ATTESTATION DE SCOLARITE</h1>
  <p>Le Directeur de l'Ecole Nationale des Sciences Appliquées Khouribga atteste que {accord(fem, "l'étudiant", "l'étudiante")} :</p>
  <p><b>{e(i['civ'])} {e(nom_complet)}</b></p>
  <p>Numéro de la carte d'identité nationale :<span class="val">{blank(i['cin'], 120)}</span></p>
  <p>Code national de {accord(fem, "l'étudiant", "l'étudiante")} :<span class="val">{blank(student['student_no'], 120)}</span></p>
  <p>{accord(fem, 'né', 'née')} le {blank(naissance, 140)} à {lieu_txt or blank('', 140)}</p>
  <p>est régulièrement {accord(fem, 'inscrit', 'inscrite')} à l'Ecole Nationale des Sciences Appliquées Khouribga pour l'année universitaire {blank(annee, 90)}.</p>
  <p><span class="lbl">Diplôme :</span>&nbsp; {blank(p['filiere'])}</p>
  <p><span class="lbl">Année :</span>&nbsp;&nbsp; {blank(annee_txt, 260)}</p>
  <div class="sign">
    <div class="who">{signature_block(sig)}</div>
    <div class="fait">Fait à {VILLE.upper()}, le {e(d_long(datetime.fromtimestamp(doc_ts / 1000).date().isoformat()))}<br>Directeur de l'ENSA Khouribga</div>
  </div>
  <div class="num">{e(req['id'])}</div>
  <div class="att-foot">
    <div class="addr"><u>Adresse :</u><span>{'<br>'.join(e(x) for x in ADRESSE)}</span><u>: العنوان</u></div>
    <div class="mention">Le présent document n'est délivré qu'en un seul exemplaire.<br>Il appartient à l'étudiant d'en faire des photocopies certifiées conformes.</div>
  </div>
</section>'''
    return wrap('Attestation de scolarité', page, draft, req['id'], sig)


# ── Recommandation de stage ────────────────────────────────────────────────
def recommandation(req, student, doc_ts, draft, sig=None):
    i, p, d = identite(student), parse_programme(student['programme']), req['data']
    civ_dest = d.get('civilite_dest') or 'Monsieur'
    art = 'le' if civ_dest == 'Monsieur' else 'la'
    fonction = d.get('fonction_dest') or ''
    titre = fonction.split()[0] if fonction else 'Directeur'
    type_stage = (d.get('type_stage') or 'Stage d’ingénieur adjoint')
    filiere = f', filière : <b>{e(p["filiere"])}</b>' if p['cycle'] != 'prepa' else ''
    nom = f'{i["prenom"].upper()} {i["nom"].upper()}'
    page = f'''
<section class="page lh reco{' draft' if draft else ''}">
  <img class="entete" src="/assets/doc-entete.png" alt="Université Sultan Moulay Slimane — ENSA Khouribga">
  <div class="date"><b>{VILLE}, le {e(d_short(doc_ts))}</b></div>
  <div class="dest">Le Directeur de l'Ecole Nationale des Sciences Appliquées<br>Khouribga<br>A {e(civ_dest)} {art} {e(fonction)}<br>{e(d.get('organisme') or '')}<br>{e(d.get('ville') or '')}</div>
  <div class="objet">Objet : Recommandation de stage.</div>
  <p class="salut">{e(civ_dest)},</p>
  <p>L'Ecole Nationale des Sciences Appliquées de Khouribga est un établissement public appartenant à l'Université Sultan Moulay Slimane et ayant pour objectif principal la formation d'ingénieurs capables d'agir et de superviser toutes opérations dans les domaines techniques et managériaux.</p>
  <p>Pour réussir cette formation, l'ENSA de Khouribga offre à ses élèves ingénieurs un enseignement scientifique et technique moderne en adéquation avec les nouvelles orientations technologiques et économiques du monde professionnel.</p>
  <p>Dans le but de développer davantage l'esprit d'initiative chez l'élève ingénieur de notre établissement nous vous demandons d'accueillir {e(i['abbr'])} <b>{e(nom)}</b> {accord(i['fem'], 'inscrit', 'inscrite')} en <b>{blank(niveau(p), 200)}</b>{filiere}, sous CNE N° <b>{blank(student['student_no'], 110)}</b>, afin d'effectuer un {e(type_stage[0].lower() + type_stage[1:])} au sein de votre établissement du <b>{blank(d_short(d.get('debut') or ''), 80)}</b> au <b>{blank(d_short(d.get('fin') or ''), 80)}</b>.</p>
  <p>Nos stagiaires sont tenus de contracter une assurance personnelle et doivent se conformer à la réglementation de votre établissement notamment en ce qui concerne la discipline et l'horaire.</p>
  <p>En vous remerciant de l'intérêt que vous accordez à notre requête, nous vous prions d'agréer {e(civ_dest)} {art} {e(titre)}, l'expression de notre grande considération.</p>
  <div class="sign">{signature_block(sig)}</div>
  <img class="pied" src="/assets/doc-pied.png" alt="ENSA Khouribga, Bd Béni Amir, BP 77, Khouribga 25000 Maroc">
</section>'''
    return wrap('Recommandation de stage', page, draft, req['id'], sig)


# ── Convention de stage ────────────────────────────────────────────────────
def convention(req, student, doc_ts, draft, sig=None):
    i, p, d = identite(student), parse_programme(student['programme']), req['data']
    nom = f'{i["nom"].upper()} {i["prenom"].upper()}'
    niv = niveau(p)
    type_stage = d.get('type_stage') or 'Stage d’ingénieur adjoint'
    objectif = OBJECTIFS.get(type_stage, OBJECTIFS['Stage d’ingénieur adjoint'])
    encadrant = d.get('encadrant') or ''
    if encadrant and not encadrant.lower().startswith('pr'):
        encadrant = 'Pr. ' + encadrant
    tuteur = d.get('tuteur') or ''
    head = '<img class="entete" src="/assets/doc-entete.png" alt="Université Sultan Moulay Slimane — ENSA Khouribga">'
    foot = '<img class="pied" src="/assets/doc-pied.png" alt="ENSA Khouribga, Bd Béni Amir, BP 77, Khouribga 25000 Maroc">'
    cls = 'page lh conv' + (' draft' if draft else '')
    filiere_line = f'Filière : <b>{e(p["filiere"])}</b><br>' if p['cycle'] != 'prepa' else ''
    page1 = f'''
<section class="{cls}">{head}
  <div class="date">{VILLE}, le {e(d_short(doc_ts))}</div>
  <h1>CONVENTION DE STAGE</h1>
  <h2>Article 1 :</h2>
  <p>La présente convention règle les rapports de l'entreprise : <b>{e(d.get('organisme') or '')}</b><br>
  Située : <b>{blank(d.get('adresse_org'), 260)}</b><br>
  Tél : <b>{blank(d.get('tel_org'), 140)}</b><br>
  Représentée par : <b>{e(d.get('representant') or '')}</b><br>
  Occupant la fonction de : <b>{e(d.get('fonction_rep') or '')}</b></p>
  <div class="gap"></div>
  <p><b>ET l'Ecole Nationale des Sciences Appliquées Khouribga</b> (ENSA Khouribga) représentée par son Directeur, concernant le stage de la {e(niv) or blank('', 200)}.</p>
  <div class="gap"></div>
  <p>Nom et Prénom : <b>{e(nom)}</b><br>
  Niveau d'études : <b>{blank(niv, 200)}</b><br>
  {filiere_line}Période de stage : <b>{blank(d_short(d.get('debut') or ''), 80)}</b> au <b>{blank(d_short(d.get('fin') or ''), 80)}</b>.<br>
  Thème du stage : <b>{e(d.get('theme') or '')}</b></p>
  <h2>Article 2 :</h2>
  <p>Le stage à effectuer est un {e(type_stage[0].lower() + type_stage[1:])}, {e(objectif)}</p>
  <h2>Article 3 :</h2>
  <p>Le stage est d'une durée de : <b>{blank(duree(d.get('debut'), d.get('fin')), 80)}</b>.</p>
  <h2>Article 4 :</h2>
  <p>Le stage est effectué sous la responsabilité scientifique de :<br>
  {('<b>' + e(tuteur) + '</b>') if tuteur else blank('', 230)} pour l'organisme d'accueil et<br>
  {('<b>' + e(encadrant) + '</b>') if encadrant else blank('', 230)} pour l'ENSA Khouribga.</p>
  <div class="gap"></div>
  <p>Le programme de stage est établi par les deux responsables scientifiques en tenant compte de la formation académique du stagiaire ainsi que de la disponibilité des moyens humains et matériels de l'entreprise. Cette dernière se réserve le droit de réorienter l'apprentissage en fonction des qualifications du stagiaire et du rythme des activités professionnelles.</p>
  <h2>Article 5 :</h2>
  <p>Pendant la durée de son stage, le stagiaire demeure étudiant de l'ENSA Khouribga et sera couvert par une assurance contractée par ses soins auprès d'une compagnie d'assurance, qui couvrira les risques que peut impliquer sa présence au sein de l'entreprise.</p>
  {foot}
</section>'''
    page2 = f'''
<section class="{cls}">{head}
  <h2 style="margin-top:8mm">Article 6 :</h2>
  <p>Pendant son stage, le stagiaire est soumis à la discipline générale et au règlement intérieur de l'entreprise, notamment en ce qui concerne le secret professionnel et l'organisation du travail (horaires). En cas de non respect de ces dispositions, l'entreprise se réserve le droit de mettre fin au stage après en avoir prévenu le directeur de l'ENSA Khouribga.</p>
  <h2>Article 7 :</h2>
  <p>Le stagiaire ne peut prétendre à aucun salaire de l'entreprise : il pourrait recevoir, soit une indemnité forfaitaire de remboursement de frais, soit, une gratification dont le montant et l'octroi sont laissés à la discrétion de l'entreprise.</p>
  <h2>Article 8 :</h2>
  <p>A la fin du séjour au sein de l'entreprise, une grille d'évaluation (ci-jointe) sera remplie par le responsable de stage dans l'entreprise afin d'apprécier le travail, le comportement et les aptitudes du stagiaire.</p>
  <h2>Article 9 :</h2>
  <p>Au terme de son stage, l'étudiant doit rédiger son rapport du stage. Il s'agit d'un travail individuel, il est aussi un outil qui permet aux deux responsables scientifiques d'apprécier l'ampleur et la qualité de la mission du stagiaire.</p>
  <h2>Article 10 :</h2>
  <p>Le stagiaire étant tenu par le secret professionnel, il s'engage à ne communiquer en aucun cas les informations recueillies lors du stage sans l'accord préalable de la direction de l'entreprise.</p>
  <h2>Article 11 :</h2>
  <p>Le stage étant obligatoire, le stagiaire est considéré comme ayant donné son consentement aux clauses de la présente convention.</p>
  <div class="lu">LU ET APPROUVE</div>
  <div class="sig{' signed' if sig else ''}">
    <div><b>Le Directeur de l'ENSA Khouribga</b>{signature_block(sig, compact=True) if sig else ''}</div><div><b>Le Directeur de l'Entreprise</b></div>
    <div><b>Le Responsable pédagogique</b>{e(encadrant)}</div><div><b>L'Etudiant stagiaire</b>{e(nom)}</div>
  </div>
  {foot}
</section>'''
    return wrap('Convention de stage', page1 + page2, draft, req['id'], sig)


RENDERERS = {'attestation': attestation, 'convention': convention, 'recommandation': recommandation}


def render(req, student, draft):
    """req : dict(id, type, data, status, closed_at, signature) ; student : ligne users.

    req['signature'] (dict name/title/at/code, vérifiée par le serveur) déclenche l'apposition
    de la signature électronique ; sans elle, le document garde la zone de signature manuelle."""
    doc_ts = req['closed_at'] if (req['status'] == 'prete' and req['closed_at']) else int(datetime.now().timestamp() * 1000)
    sig = None if draft else req.get('signature')
    return RENDERERS[req['type']](req, student, doc_ts, draft, sig)
