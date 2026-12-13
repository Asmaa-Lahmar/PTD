"""Tests de bout en bout du serveur Portail Scolarité, sur une base temporaire.

    python serveur/test_portail.py
"""
import base64
import json
import struct
import zlib
import os
import re
import sys
import tempfile
import threading
import urllib.error
import urllib.request
import uuid
from pathlib import Path

TMP = tempfile.mkdtemp(prefix='portail-test-')
os.environ['PORTAIL_DATA'] = TMP
sys.path.insert(0, str(Path(__file__).resolve().parent))
import portail  # noqa: E402

PDF = b'%PDF-1.4\n' + bytes(range(256)) * 40 + b'\r\n\r\n--fin\r\n%%EOF'
PNG = b'\x89PNG\r\n\x1a\n' + os.urandom(3000)


def png(w, h):
    """Vraie image PNG (gris uni) de w x h pixels."""
    chunk = lambda t, d: struct.pack('>I', len(d)) + t + d + struct.pack('>I', zlib.crc32(t + d))  # noqa: E731
    raw = b''.join(b'\x00' + b'\x80' * w for _ in range(h))
    return b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', w, h, 8, 0, 0, 0, 0)) + chunk(b'IDAT', zlib.compress(raw)) + chunk(b'IEND', b'')


class Client:
    def __init__(self, base, espace):
        self.base, self.espace, self.cookie = base, espace, None

    def req(self, method, path, body=None, files=None, headers=None, raw=False):
        h = {'X-Espace': self.espace}
        data = None
        if files is not None:
            boundary = uuid.uuid4().hex
            parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="payload"\r\n\r\n'.encode() + json.dumps(body).encode() + b'\r\n']
            for name, (filename, content) in files.items():
                parts.append(f'--{boundary}\r\nContent-Disposition: form-data; name="{name}"; filename="{filename}"\r\nContent-Type: application/octet-stream\r\n\r\n'.encode() + content + b'\r\n')
            data = b''.join(parts) + f'--{boundary}--\r\n'.encode()
            h['Content-Type'] = 'multipart/form-data; boundary=' + boundary
        elif body is not None:
            data = json.dumps(body).encode()
            h['Content-Type'] = 'application/json'
        if self.cookie:
            h['Cookie'] = self.cookie
        h.update(headers or {})
        r = urllib.request.Request(self.base + path, data=data, method=method, headers={k: v for k, v in h.items() if v is not None})
        try:
            with urllib.request.urlopen(r) as res:
                status, payload, hdrs = res.status, res.read(), res.headers
        except urllib.error.HTTPError as e:
            status, payload, hdrs = e.code, e.read(), e.headers
        if hdrs.get('Set-Cookie'):
            self.cookie = hdrs['Set-Cookie'].split(';')[0]
        if raw:
            return status, payload, hdrs
        return status, (json.loads(payload) if payload else None)

    def login(self, email, password):
        return self.req('POST', '/api/session', {'email': email, 'password': password, 'espace': self.espace})

    def state(self):
        status, body = self.req('GET', '/api/state')
        assert status == 200, (status, body)
        return body


def main():
    sys.stdout.reconfigure(encoding='utf-8', errors='replace')
    lines = portail.initialise(demo=True)
    creds = {l.split()[1]: l.split()[2] for l in lines}
    srv = portail.http.server.ThreadingHTTPServer(('127.0.0.1', 0), portail.Handler)
    srv.secure_cookies = False
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    base = f'http://127.0.0.1:{srv.server_address[1]}'
    ok = 0

    def check(cond, label):
        nonlocal ok
        if not cond:
            raise AssertionError(label)
        ok += 1
        print('  ✓', label)

    ines, yanis, agent = Client(base, 'etudiant'), Client(base, 'etudiant'), Client(base, 'agent')
    INES, YANIS, SAMIRA = 'salma.benali@usms.ac.ma', 'youssef.alaoui@usms.ac.ma', 'samira.haddad@usms.ma'

    print('Authentification')
    check(ines.login(INES, 'mauvais')[0] == 401, 'mot de passe faux refusé')
    check(Client(base, 'agent').login(INES, creds[INES])[0] == 403, 'compte étudiant refusé sur le back-office')
    check(ines.login(INES, creds[INES])[0] == 200, 'connexion étudiante')
    check(yanis.login(YANIS, creds[YANIS])[0] == 200, 'connexion second étudiant')
    check(agent.login(SAMIRA, creds[SAMIRA])[0] == 200, 'connexion agent')
    check(Client(base, 'etudiant').req('GET', '/api/state')[0] == 401, 'API refusée sans session')
    st, body, h = Client(base, 'etudiant').req('GET', '/mes-demandes.html', raw=True)
    check(b'id="form"' in body and b'login-title' in body, 'page protégée redirigée vers la connexion')
    st, body, h = Client(base, 'agent').req('GET', '/serveur/portail.py', raw=True)
    check(st == 404, 'sources serveur non exposées')
    st, body, h = ines.req('GET', '/file-traitement.html', raw=True)
    check(b'Connexion' in body, 'back-office inaccessible avec une session étudiante')

    print('Lecture et cloisonnement')
    s = ines.state()
    check(s['me']['name'] == 'Salma Benali' and len(s['requests']) == 4 and s['me']['signature'] is None, 'l’étudiante voit ses 4 demandes')
    check(all(r['student']['id'] == s['me']['id'] for r in s['requests']), 'aucune demande d’un autre étudiant')
    check(len(s['notifications']) == 5 and sum(not n['read'] for n in s['notifications']) == 2, 'notifications de démonstration')
    conv_demo = next(r for r in s['requests'] if r['type'] == 'convention')
    check(conv_demo['status'] == 'a_signer' and conv_demo['needsSignature'] and conv_demo['signature'] and conv_demo['cosign']['url'], 'démo : convention pré-signée, en attente de l’encadrant')
    check(all(r['signature'] and r['signature']['code'] for r in s['requests'] if r['status'] == 'prete' and r['needsSignature']), 'démo : documents prêts signés électroniquement')
    check(len(yanis.state()['requests']) == 0, 'second étudiant : aucune demande')
    a = agent.state()
    check(len(a['requests']) >= 60 and a['agent']['name'] == 'Samira Haddad', 'l’agent voit toute la file')
    st, _, h = ines.req('GET', '/api/state', raw=True)
    check(ines.req('GET', '/api/state', headers={'If-None-Match': h['ETag']}, raw=True)[0] == 304, 'ETag : 304 si rien n’a changé')

    print('Dépôt et documents pré-signés')
    st, body = ines.req('POST', '/api/demandes', {'type': 'attestation', 'data': portail.defaults_for('attestation')}, files={})
    check(st == 200 and re.match(r'DEM-\d{4}-\d{4}', body['result']['id']), 'attestation déposée')
    rid = body['result']['id']
    r = next(x for x in body['state']['requests'] if x['id'] == rid)
    check(r['status'] == 'prete' and r['instant'] and r['closedAt'] and r['agent'] is None, 'attestation pré-signée : délivrée immédiatement, sans agent')
    sig_code = (r['signature'] or {}).get('code')
    check(r['signature'] and re.fullmatch(r'([0-9A-F]{4}-){4}[0-9A-F]{4}', sig_code) and r['signature']['name'] == 'Youssef EL HADFI', 'signature électronique apposée au dépôt')
    check(r['verifyCode'] == sig_code, 'code de vérification exposé à l’étudiante')
    check(any(n['reqId'] == rid and n['kind'] == 'prete' for n in body['state']['notifications']), 'notification « document prêt »')
    check(any(h.get('status') == 'prete' and 'signé électroniquement' in h['note'] for h in r['history']), 'délivrance tracée dans l’historique')
    st, body = ines.req('POST', '/api/demandes', {'type': 'attestation', 'data': {**portail.defaults_for('attestation'), 'motif': 'Autre'}}, files={})
    check(st == 400 and 'Précisez' in body['error'], 'champ conditionnel obligatoire vérifié')
    st, body = ines.req('POST', '/api/demandes', {'type': 'attestation', 'data': {**portail.defaults_for('attestation'), 'annee': '1999'}}, files={})
    check(st == 400, 'valeur hors liste refusée')
    data = {**portail.defaults_for('carte'), 'raison': 'Vol'}
    check(ines.req('POST', '/api/demandes', {'type': 'carte', 'data': data}, files={})[0] == 400, 'justificatif obligatoire exigé')
    check(ines.req('POST', '/api/demandes', {'type': 'carte', 'data': data}, files={'declaration': ('id.txt', b'hello')})[0] == 415, 'format de fichier refusé')
    st, body = ines.req('POST', '/api/demandes', {'type': 'carte', 'data': data}, files={'declaration': ('récépissé vol.pdf', PDF)})
    check(st == 200, 'dépôt avec pièce PDF')
    rid2 = body['result']['id']
    r2 = next(x for x in body['state']['requests'] if x['id'] == rid2)
    check(r2['status'] == 'soumise' and not r2['instant'], 'duplicata de carte : circuit de l’accueil')
    st, body = ines.req('POST', '/api/demandes', {'type': 'reussite', 'data': {**portail.defaults_for('reussite'), 'parcours': 'Économie', 'parchemin': True}}, files={})
    check(st == 200 and next(x for x in body['state']['requests'] if x['id'] == body['result']['id'])['status'] == 'prete', 'réussite : plus d’option parchemin, toujours délivrée sans agent')
    f = r2['files'][0]
    st, content, h = ines.req('GET', f'/api/fichiers/{f["id"]}', raw=True)
    check(st == 200 and content == PDF, 'pièce téléchargée intacte par l’étudiante')
    check(agent.req('GET', f'/api/fichiers/{f["id"]}', raw=True)[1] == PDF, 'pièce téléchargeable par l’agent')
    check(yanis.req('GET', f'/api/fichiers/{f["id"]}', raw=True)[0] == 404, 'pièce invisible pour un autre étudiant')
    check(agent.req('POST', '/api/demandes', {'type': 'attestation', 'data': {}}, files={})[0] == 403, 'un agent ne dépose pas de demande')
    st, body = ines.req('POST', '/api/demandes', {'type': 'reussite', 'data': {**portail.defaults_for('reussite'), 'parcours': 'Génie Informatique'}}, files={})
    rid6 = body['result']['id']
    check(next(x for x in body['state']['requests'] if x['id'] == rid6)['status'] == 'prete', 'attestation de réussite numérique : délivrée immédiatement')
    html = ines.req('GET', f'/api/demandes/{rid6}/document', raw=True)[1].decode()
    check('ATTESTATION DE REUSSITE' in html and 'Génie Informatique' in html and 'Diplôme d’Ingénieur d’État' in html and 'class="qr"' in html, 'attestation de réussite : modèle, diplôme et QR code')

    print('Relevé de notes en français : téléchargement immédiat')
    st, body = ines.req('POST', '/api/demandes', {'type': 'releve', 'data': {**portail.defaults_for('releve'), 'semestres': ['S5', 'S6', 'S7']}}, files={})
    ridr = body['result']['id']
    r = next(x for x in body['state']['requests'] if x['id'] == ridr)
    check(r['status'] == 'prete' and r['instant'] and r['signature'] and r['agent'] is None, 'relevé français signé : délivré immédiatement, sans agent')
    st, html, _ = ines.req('GET', f'/api/demandes/{ridr}/document', raw=True)
    html = html.decode()
    check(st == 200 and 'RELEVE DE NOTES' in html and 'S7' in html and 'Moyenne du semestre' in html and 'class="qr"' in html and html.count('<section') == 2,
          'relevé : modèle, semestres (2 pages), moyennes et QR code')
    check(html == ines.req('GET', f'/api/demandes/{ridr}/document', raw=True)[1].decode(), 'relevé : notes stables d’un téléchargement à l’autre')
    manu = {**portail.defaults_for('releve'), 'semestres': ['S5'], 'signature_electronique': False}
    st, body = ines.req('POST', '/api/demandes', {'type': 'releve', 'data': manu}, files={})
    r = next(x for x in body['state']['requests'] if x['id'] == body['result']['id'])
    check(r['status'] == 'soumise' and not r['instant'], 'relevé à signature manuscrite : traité par le service')

    print('Workflow back-office (relevé de notes en anglais)')
    st, body = ines.req('POST', '/api/demandes', {'type': 'releve', 'data': {**portail.defaults_for('releve'), 'semestres': ['S5'], 'langue': 'Anglais', 'destinataire': 'Université Laval'}}, files={})
    ridw = body['result']['id']
    r = next(x for x in body['state']['requests'] if x['id'] == ridw)
    check(r['status'] == 'soumise' and len(r['history']) == 2 and r['history'][1].get('auto') and not r['instant'], 'relevé : historique initial + acheminement')
    check(ines.req('POST', f'/api/demandes/{ridw}/statut', {'status': 'en_cours'})[0] == 403, 'étudiant : changement de statut refusé')
    check(agent.req('POST', f'/api/demandes/{ridw}/statut', {'status': 'en_cours', 'from': 'en_cours'})[0] == 409, 'conflit détecté (statut modifié entre-temps)')
    check(agent.req('POST', f'/api/demandes/{ridw}/statut', {'status': 'prete', 'from': 'soumise'})[0] == 409, 'transition non autorisée')
    st, body = agent.req('POST', f'/api/demandes/{ridw}/statut', {'status': 'en_cours', 'from': 'soumise'})
    r = next(x for x in body['state']['requests'] if x['id'] == ridw)
    check(st == 200 and r['agent'] == 'Samira Haddad', 'prise en charge, agent affecté')
    check(agent.req('POST', f'/api/demandes/{ridw}/statut', {'status': 'info_requise', 'from': 'en_cours'})[0] == 400, 'complément sans message refusé')
    check(agent.req('POST', f'/api/demandes/{ridw}/statut', {'status': 'info_requise', 'note': 'Précisez la session.', 'from': 'en_cours'})[0] == 200, 'complément demandé')
    check(agent.req('POST', f'/api/demandes/{ridw}/relance', {})[1]['result']['ok'] is True, 'relance enregistrée')
    check(agent.req('POST', f'/api/demandes/{ridw}/relance', {})[1]['result']['ok'] is False, 'une seule relance par jour')
    s = ines.state()
    check(sum(n['reqId'] == ridw and n['kind'] == 'info_requise' for n in s['notifications']) == 2, 'étudiante notifiée (demande + rappel)')
    check(yanis.req('POST', f'/api/demandes/{ridw}/complement', {'text': 'x'}, files={})[0] == 404, 'complément refusé à un autre étudiant')
    st, body = ines.req('POST', f'/api/demandes/{ridw}/complement', {'text': 'Session normale.'}, files={'fichier': ('scan.png', PNG)})
    r = next(x for x in body['state']['requests'] if x['id'] == ridw)
    check(st == 200 and r['status'] == 'en_cours' and r['files'][0]['field'] == 'complement', 'complément envoyé avec pièce, traitement relancé')
    check(ines.req('POST', f'/api/demandes/{ridw}/complement', {'text': 'encore'}, files={})[0] == 409, 'complément hors statut refusé')
    check(agent.req('POST', f'/api/demandes/{ridw}/statut', {'status': 'prete', 'from': 'en_cours'})[0] == 409, 'document officiel : signature obligatoire avant « prête »')
    st, body = agent.req('POST', f'/api/demandes/{ridw}/statut', {'status': 'a_signer', 'from': 'en_cours'})
    r = next(x for x in body['state']['requests'] if x['id'] == ridw)
    check(st == 200 and r['status'] == 'a_signer' and r['signature'] is None, 'envoyée à la signature')
    st, body = agent.req('POST', f'/api/demandes/{ridw}/statut', {'status': 'prete', 'note': 'Disponible.', 'from': 'a_signer'})
    r = next(x for x in body['state']['requests'] if x['id'] == ridw)
    check(r['status'] == 'prete' and r['closedAt'] and r['signature'], 'relevé signé, prêt et clôturé')
    check(agent.req('POST', f'/api/demandes/{ridw}/statut', {'status': 'refusee', 'note': 'x'})[0] == 409, 'demande clôturée figée')
    check(agent.req('POST', f'/api/demandes/{rid2}/transfert', {'service': 'centrale'})[0] == 200, 'transfert de service')
    r = next(x for x in agent.state()['requests'] if x['id'] == rid2)
    check(r['service'] == 'centrale' and r['status'] == 'soumise' and r['agent'] is None, 'transfert : service changé, attribution remise à zéro')
    papier = {**portail.defaults_for('attestation'), 'format': 'Papier'}
    st, body = ines.req('POST', '/api/demandes', {'type': 'attestation', 'data': papier}, files={})
    rid5 = body['result']['id']
    r5 = next(x for x in body['state']['requests'] if x['id'] == rid5)
    check(r5['status'] == 'prete' and r5['instant'] and 'format' not in r5['data'], 'attestation : plus de format papier, téléchargement direct')
    check(ines.req('GET', f'/api/demandes/{rid5}/document', raw=True)[0] == 200, 'attestation : téléchargeable sans agent')
    check(portail.needs_signature('attestation', {'format': 'Papier'}) is False and portail.needs_signature('releve', {}) is True, 'demandes antérieures à l’option')

    print('Documents officiels et QR codes')
    st, html, h = ines.req('GET', f'/api/demandes/{rid}/document', raw=True)
    html = html.decode()
    check(st == 200 and 'ATTESTATION DE SCOLARITE' in html and 'BENALI' in html and 'R130418726' in html and 'BE912345' in html, 'attestation : document de l’étudiante')
    check('Mademoiselle' in html and 'régulièrement inscrite' in html and '3ème année Génie Informatique' in html, 'attestation : civilité, accords et année')
    check("default-src 'none'" in h['Content-Security-Policy'], 'document servi avec une CSP restrictive')
    check('Signé électroniquement' in html and sig_code in html and 'class="seal"' in html, 'document : bloc de signature électronique')
    url = f'{base}/verifier.html?ref={rid}&c={sig_code}'
    check('class="qrv"' in html and portail.qr.svg(url) in html, 'document : QR code encodant l’URL de vérification')
    st, body = Client(base, 'public').req('GET', f'/api/verifier?ref={rid}&c={sig_code}')
    check(st == 200 and body['valid'] and body['holder'] == 'Salma Benali' and body['signedBy'] == 'Youssef EL HADFI' and '•' in body['studentNo'], 'vérification publique : document authentique')
    check(not Client(base, 'public').req('GET', f'/api/verifier?ref={rid}&c=AAAA-BBBB-CCCC-DDDD-EEEE')[1]['valid'], 'vérification : code inconnu refusé')
    check(not Client(base, 'public').req('GET', f'/api/verifier?ref=DEM-2026-9999&c={sig_code}')[1]['valid'], 'vérification : référence inconnue refusée')
    check(Client(base, 'public').req('GET', '/verifier.html', raw=True)[0] == 200, 'page publique de vérification')
    check(portail.verify_signature(portail.db().execute('SELECT * FROM requests WHERE id = ?', (rid,)).fetchone()), 'signature vérifiable (HMAC)')
    portail.db().execute("UPDATE requests SET data = replace(data, '2026', '2027') WHERE id = ?", (rid,))
    check(not portail.verify_signature(portail.db().execute('SELECT * FROM requests WHERE id = ?', (rid,)).fetchone()), 'signature invalidée si la demande est altérée')
    check(not Client(base, 'public').req('GET', f'/api/verifier?ref={rid}&c={sig_code}')[1]['valid'], 'vérification : document falsifié détecté')
    check('id="pdf"' in html and 'Attestation-de-scolarite-' + rid + '.pdf' in html, 'bouton « Télécharger le PDF » et nom de fichier')
    check(all(ines.req('GET', '/assets/vendor/' + f, raw=True)[0] == 200 for f in ('jspdf.umd.min.js', 'html2canvas.min.js')), 'bibliothèques PDF servies localement')
    check(yanis.req('GET', f'/api/demandes/{rid}/document', raw=True)[0] == 404, 'document invisible pour un autre étudiant')
    check(ines.req('GET', f'/api/demandes/{rid2}/document', raw=True)[0] == 404, 'duplicata de carte : pas de document généré')
    reco = {**portail.defaults_for('recommandation'), 'fonction_dest': 'Directeur des Ressources Humaines <b>', 'organisme': 'Pôle Industriel Groupe OCP Jorf Lasfar',
            'ville': 'El Jadida', 'debut': '2027-07-01', 'fin': '2027-08-31'}
    st, body = ines.req('POST', '/api/demandes', {'type': 'recommandation', 'data': reco}, files={})
    rid3 = body['result']['id']
    r3 = next(x for x in body['state']['requests'] if x['id'] == rid3)
    check(st == 200 and r3['service'] == 'stages' and r3['status'] == 'prete', 'recommandation de stage : pré-signée, délivrée immédiatement')
    st, html, _ = ines.req('GET', f'/api/demandes/{rid3}/document', raw=True)
    html = html.decode()
    check(st == 200 and 'Recommandation de stage.' in html and 'class="qrv"' in html and 'class="page lh reco"' in html, 'recommandation : document signé avec QR code')
    check('Mlle. <b>SALMA BENALI</b>' in html and '01/07/2027' in html and '31/08/2027' in html and "3ème Année Cycle d&#x27;Ingénieur" in html, 'recommandation : étudiante, niveau et période')
    check('&lt;b&gt;' in html and 'Humaines <b>' not in html, 'saisie de l’étudiant échappée dans le document')

    print('Convention : pré-signée, signature de l’encadrant et de l’étudiant')
    conv = {**portail.defaults_for('convention'), 'organisme': 'OCP', 'adresse_org': 'Avenue Hassan II - Khouribga Maroc', 'tuteur': 'M. Alami',
            'tuteur_email': 'alami@ocp.ma', 'encadrant': 'Hamza Khalfi', 'encadrant_email': 'h.khalfi@usms.ma', 'debut': '2027-06-15', 'fin': '2027-08-15'}
    check(ines.req('POST', '/api/demandes', {'type': 'convention', 'data': {**conv, 'adresse_org': ''}}, files={})[0] == 400, 'convention : adresse de l’organisme obligatoire')
    check(ines.req('POST', '/api/demandes', {'type': 'convention', 'data': {**conv, 'encadrant': ''}}, files={})[0] == 400, 'convention : encadrant pédagogique obligatoire')
    sig_img = 'data:image/png;base64,' + base64.b64encode(png(300, 100)).decode()
    check(ines.req('POST', '/api/demandes', {'type': 'convention', 'data': conv}, files={})[0] == 400, 'convention : signature de l’étudiante obligatoire')
    check(ines.req('POST', '/api/demandes', {'type': 'convention', 'data': conv, 'signature': 'data:image/png;base64,AAAA'}, files={})[0] == 400, 'convention : signature invalide refusée')
    st, body = ines.req('POST', '/api/demandes', {'type': 'convention', 'data': conv, 'signature': sig_img}, files={})
    rid4 = body['result']['id']
    r4 = next(x for x in body['state']['requests'] if x['id'] == rid4)
    check(r4['status'] == 'a_signer' and r4['signature'] and r4['cosign']['url'] and r4['cosign']['name'] == 'Hamza Khalfi', 'convention pré-signée par la direction, lien pour l’encadrant')
    check(r4['studentSign'] and 'lors de la saisie' in r4['history'][-1]['note'], 'convention : signée par l’étudiante dans le formulaire')
    token = re.search(r't=([0-9a-f]{32})', r4['cosign']['url']).group(1)
    check(any(n['reqId'] == rid4 and n['kind'] == 'a_signer' for n in body['state']['notifications']), 'étudiante notifiée : convention pré-signée')
    st, html, _ = ines.req('GET', f'/api/demandes/{rid4}/document', raw=True)
    html = html.decode()
    check(st == 200 and 'CONVENTION DE STAGE' in html and 'Article 11' in html and '<b>2 mois</b>' in html and 'Pr. Hamza Khalfi' in html, 'convention : articles, durée et encadrant')
    check(' pending' in html and 'class="esig"' in html and 'class="qrv' not in html, 'convention en attente : signature de la direction visible, sans QR')
    check(yanis.req('GET', f'/api/demandes/{rid4}/document', raw=True)[0] == 404, 'convention invisible pour un autre étudiant')
    check(agent.req('POST', f'/api/demandes/{rid4}/statut', {'status': 'prete', 'from': 'a_signer'})[0] == 409, 'agent : la convention attend l’encadrant')
    pub = Client(base, 'public')
    check(pub.req('GET', f'/api/cosignature?ref={rid4}&t={"0" * 32}')[0] == 404, 'lien de signature : jeton faux refusé')
    check(pub.req('GET', f'/api/cosignature?ref={rid}&t={token}')[0] == 404, 'lien de signature : jeton lié à une seule convention')
    st, info = pub.req('GET', f'/api/cosignature?ref={rid4}&t={token}')
    check(st == 200 and info['student'] == 'Salma Benali' and info['status'] == 'a_signer', 'encadrant : résumé de la convention sans compte')
    check(pub.req('GET', f'/api/cosignature/document?ref={rid4}&t={token}', raw=True)[0] == 200, 'encadrant : lecture de la convention')
    check(pub.req('GET', '/signer.html', raw=True)[0] == 200, 'page publique de signature')
    check(pub.req('POST', '/api/cosignature', {'ref': rid4, 't': token, 'img': sig_img, 'accord': True}, headers={'X-Espace': None})[0] == 403, 'signature encadrant : en-tête anti-CSRF exigé')
    check(pub.req('POST', '/api/cosignature', {'ref': rid4, 't': token, 'img': 'data:image/png;base64,AAAA', 'accord': True}, headers={'X-Espace': 'public'})[0] == 400, 'signature encadrant : image invalide refusée')
    check(pub.req('POST', '/api/cosignature', {'ref': rid4, 't': token, 'img': sig_img}, headers={'X-Espace': 'public'})[0] == 400, 'signature encadrant : accord exigé')
    check(ines.req('POST', '/api/moi', {'signature': {'img': 'data:image/jpeg;base64,/9j/'}})[0] == 400, 'signature du profil : format vérifié')
    st, body = ines.req('POST', '/api/moi', {'signature': {'img': sig_img, 'source': 'scan'}})
    check(st == 200 and body['state']['me']['signature']['source'] == 'scan', 'signature du profil enregistrée (scan)')
    check(ines.req('POST', f'/api/demandes/{rid4}/signer', {})[0] == 409, 'étudiante : une seule signature par document')
    check(ines.req('POST', f'/api/demandes/{rid}/signer', {})[0] == 409, 'étudiante : signature réservée aux documents qui la requièrent')
    st, body = ines.req('POST', '/api/demandes', {'type': 'convention', 'data': {**conv, 'organisme': 'CGI Maroc'}}, files={})
    r8 = next(x for x in body['state']['requests'] if x['id'] == body['result']['id'])
    html = ines.req('GET', f'/api/demandes/{r8["id"]}/document', raw=True)[1].decode()
    check(r8['status'] == 'a_signer' and r8['studentSign'] and html.count('class="psig"') == 1, 'convention sans signature dessinée : signature du profil apposée')
    st, _ = pub.req('POST', '/api/cosignature', {'ref': rid4, 't': token, 'img': sig_img, 'accord': True}, headers={'X-Espace': 'public'})
    r4 = next(x for x in ines.state()['requests'] if x['id'] == rid4)
    check(st == 200 and r4['status'] == 'prete' and r4['cosign']['signedBy'] == 'Hamza Khalfi' and r4['cosign']['url'] is None, 'encadrant : convention signée, délivrée automatiquement')
    check(pub.req('POST', '/api/cosignature', {'ref': rid4, 't': token, 'img': sig_img, 'accord': True}, headers={'X-Espace': 'public'})[0] == 409, 'encadrant : pas de seconde signature')
    html = ines.req('GET', f'/api/demandes/{rid4}/document', raw=True)[1].decode()
    check(html.count('class="psig"') == 2 and html.count('class="qrv compact"') == 1 and r4['verifyCode'] in html, 'convention complète : signatures encadrant et étudiante, QR code')
    st, v = pub.req('GET', f'/api/verifier?ref={rid4}&c={r4["verifyCode"]}')
    check(v['valid'] and len(v['cosigned']) == 2, 'vérification : signatures de l’encadrant et de l’étudiante listées')

    print('Duplicata de carte : carte provisoire')
    st, body = ines.req('POST', '/api/demandes', {'type': 'carte', 'data': portail.defaults_for('carte')}, files={'photo': ('photo.png', png(60, 80))})
    rid7 = body['result']['id']
    r7 = next(x for x in body['state']['requests'] if x['id'] == rid7)
    check(r7['status'] == 'soumise' and r7['verifyCode'], 'duplicata déposé, carte provisoire disponible')
    st, html, h = ines.req('GET', f'/api/demandes/{rid7}/carte-provisoire', raw=True)
    html = html.decode()
    check(st == 200 and 'Carte étudiante provisoire' in html and 'R130418726' in html and 'data:image/png;base64,' in html and 'class="qr"' in html and 'Signature du titulaire' not in html, 'carte provisoire : identité, photo et QR code, sans signature de l’étudiant')
    check('Télécharger la carte (PNG)' in html and '.png"' in html and 'jspdf' not in html, 'carte provisoire : téléchargée seule, en image PNG')
    check(yanis.req('GET', f'/api/demandes/{rid7}/carte-provisoire', raw=True)[0] == 404, 'carte provisoire invisible pour un autre étudiant')
    check(ines.req('GET', f'/api/demandes/{rid}/carte-provisoire', raw=True)[0] == 404, 'carte provisoire : uniquement pour un duplicata')
    v = pub.req('GET', f'/api/verifier?ref={rid7}&c={r7["verifyCode"]}')[1]
    check(v['valid'] and v['kind'] == 'carte' and v['expiresAt'] > v['issuedAt'], 'vérification : carte provisoire valide')
    agent.req('POST', f'/api/demandes/{rid7}/statut', {'status': 'en_cours', 'from': 'soumise'})
    agent.req('POST', f'/api/demandes/{rid7}/statut', {'status': 'prete', 'from': 'en_cours'})
    check(ines.req('GET', f'/api/demandes/{rid7}/carte-provisoire', raw=True)[0] == 410, 'carte définitive prête : carte provisoire retirée')
    v = pub.req('GET', f'/api/verifier?ref={rid7}&c={r7["verifyCode"]}')[1]
    check(not v['valid'] and v['kind'] == 'carte' and 'définitive' in v['reason'], 'vérification : carte provisoire expirée signalée')

    print('Profil, préférences, notifications')
    s = ines.state()
    unread = [n['id'] for n in s['notifications'] if not n['read']]
    st, body = ines.req('POST', '/api/moi', {'read': unread, 'prefs': {'sms': True}})
    check(st == 200 and all(n['read'] for n in body['state']['notifications']) and body['state']['prefs']['sms'], 'lecture et préférences enregistrées')
    check(ines.req('POST', '/api/moi', {'profile': {'tel': 'abc'}})[0] == 400, 'téléphone invalide refusé')
    st, body = ines.req('POST', '/api/moi', {'profile': {'tel': '06 12 34 56 78', 'mail2': 'ines@exemple.fr', 'adr': '1 rue X'}})
    check(st == 200 and body['state']['profile']['tel'] == '06 12 34 56 78', 'coordonnées enregistrées')
    agent.req('POST', f'/api/demandes/{rid2}/statut', {'status': 'en_cours', 'from': 'soumise'})
    fresh = [n['id'] for n in ines.state()['notifications'] if not n['read']]
    yanis.req('POST', '/api/moi', {'read': fresh})
    check(fresh and all(not n['read'] for n in ines.state()['notifications'] if n['id'] in fresh), 'marquage des notifications d’autrui sans effet')

    print('Sécurité des requêtes')
    check(ines.req('POST', '/api/moi', {'prefs': {}}, headers={'X-Espace': None})[0] == 403, 'POST sans en-tête X-Espace refusé (CSRF)')
    check(ines.req('POST', '/api/moi', {'prefs': {}}, headers={'Origin': 'http://evil.example'})[0] == 403, 'origine étrangère refusée')
    bad = Client(base, 'etudiant')
    for _ in range(5):
        bad.login(YANIS, 'faux')
    check(bad.login(YANIS, creds[YANIS])[0] == 429, 'limitation des tentatives de connexion')

    print('Démonstration et déconnexion')
    check(ines.req('POST', '/api/demo/reinitialiser', {})[0] == 403, 'réinitialisation interdite aux étudiants')
    check(agent.req('POST', '/api/demo/reinitialiser', {})[0] == 200, 'réinitialisation par un agent')
    check(len(ines.state()['requests']) == 4, 'données de démonstration recréées')
    check(ines.req('POST', '/api/logout', {})[0] == 200 and ines.req('GET', '/api/state')[0] == 401, 'déconnexion : session révoquée')

    srv.shutdown()
    print(f'\n{ok} vérifications réussies.')


if __name__ == '__main__':
    main()
