# Portail Scolarité — application complète

Les écrans HTML du portail (index, nouvelle demande, mes demandes, notifications, profil, file de traitement, tableau de bord, statistiques) sont désormais servis par un vrai serveur avec base de données. L'interface est inchangée.

## Démarrer

Python 3.10 ou plus, aucune dépendance à installer.

```powershell
python serveur/portail.py
```

ou double-cliquez sur `demarrer-portail.bat`, puis ouvrez **http://127.0.0.1:8766**.

Au premier démarrage, des comptes de démonstration sont créés avec des mots de passe aléatoires, affichés dans la console et enregistrés dans `serveur/donnees/comptes-demo.txt` :

| Compte | Espace |
|---|---|
| salma.benali@usms.ac.ma | Étudiant (Génie Informatique, avec demandes d'exemple) |
| youssef.alaoui@usms.ac.ma | Étudiant (aucune demande) |
| samira.haddad@usms.ma, karim.bennani@…, nadia.tazi@…, hamid.ouazzani@… | Back-office (scolarité, examens, diplômes, stages) |

L'espace étudiant et le back-office ont des sessions séparées : vous pouvez être connecté·e aux deux dans deux onglets du même navigateur. Ils se mettent à jour en direct.

## Ce que fait le serveur

- **Authentification** : mot de passe (PBKDF2-SHA256), sessions de 8 h côté serveur, cookies HttpOnly SameSite=Strict, limitation des tentatives, déconnexion.
- **Rôles** : un étudiant ne voit et ne modifie que ses demandes, ses notifications et son profil ; seuls les agents accèdent au back-office et changent les statuts. Les pages sont protégées côté serveur.
- **Workflow** : dépôt validé champ par champ (mêmes règles que le formulaire), acheminement automatique vers le service, délai cible en jours ouvrés, prise en charge, complément, relance (une par jour), reprise, transfert, prête, refus motivé. Transitions contrôlées, conflits détectés si deux agents agissent en même temps.
- **Notifications** : créées pour l'étudiant concerné à chaque étape ; lecture et préférences enregistrées.
- **Pièces justificatives** : PDF, JPEG ou PNG (5 Mo maximum, type vérifié sur le contenu), stockées dans `serveur/donnees/fichiers/`, téléchargeables par leur propriétaire et par les agents (section « Pièces jointes »).
- **Données** : SQLite dans `serveur/donnees/portail.sqlite`. Ne publiez pas le dossier `serveur/donnees`.

## Documents officiels (modèles ENSA Khouribga)

Le serveur produit les documents au format des modèles papier de l'école (`serveur/documents.py`) :

- **Attestation de scolarité** (Service des Affaires Estudiantines, en-tête bilingue) ;
- **Convention de stage** (2 pages, articles 1 à 11, durée calculée) ;
- **Recommandation de stage** (lettre du Directeur à l'entreprise), nouveau type de demande traité par le Centre de carrière – stages.

L'agent ouvre un **aperçu** (filigrane « APERÇU — NON SIGNÉ ») depuis la file de traitement ; l'étudiant ouvre le document quand la demande est **prête**. Le bouton facultatif « Télécharger le PDF » enregistre directement un fichier PDF ; « Imprimer » reste disponible ; il n'est valable qu'avec le cachet et la signature de l'école. Le signataire (`SIGNATAIRE`), l'adresse et la ville se règlent en tête de `serveur/documents.py`. L'état civil (civilité, CIN, date et lieu de naissance) vient du compte étudiant :

```powershell
python serveur/portail.py compte --email prenom.nom@usms.ac.ma --nom "Prénom Nom" --role etudiant --numero R130000999 --formation "Génie Informatique — 2e année" --civilite Mademoiselle --prenom Prénom --nom-famille Nom --cin AB123456 --naissance 2004-01-01 --lieu Khouribga
```

## Documents pré-signés, signatures et QR codes

**Téléchargement direct, sans demande.** L’attestation de scolarité, l’attestation de réussite, la recommandation de stage et le relevé de notes en français (avec signature électronique) sont pré-signés : depuis l’onglet « Documents », l’étudiant choisit le document, complète les informations et le PDF signé se télécharge aussitôt. Il n’y a ni demande à envoyer ni validation d’un agent ; le document reste disponible dans « Mes demandes » (une trace est conservée pour le QR code de vérification). Les options « papier » et « parchemin » ont été retirées ; les anciennes demandes de ce type restent traitées normalement. Seuls le relevé de notes (le portail ne détient pas les notes) et le duplicata de carte étudiante passent encore par un service.

**Convention de stage.** Elle est pré-signée par la direction dès le dépôt. Il ne manque que la signature de l'encadrant pédagogique (champ désormais obligatoire). L'étudiant lui transmet un lien personnel (bouton « Copier » ou « Envoyer par e-mail » dans « Mes demandes » ; l'agent peut aussi copier le lien). L'encadrant ouvre `signer.html` sans compte, relit la convention, signe dans l'espace blanc et la convention complète est délivrée automatiquement. Le lien est un jeton HMAC propre à chaque convention ; il cesse de fonctionner une fois la convention signée.

**Signature de l'étudiant.** Dans « Mon profil », l'étudiant enregistre sa signature, soit en signant à l'écran (doigt, stylet ou souris), soit en important une photo ou un scan : le fond est retiré automatiquement (seuillage d'Otsu) et seule l'encre est conservée. Il l'appose ensuite en un clic sur les documents qui la requièrent (convention) ; elle figure aussi sur la carte provisoire.

**Duplicata de carte étudiante.** Dès l'envoi de la demande, une carte étudiante numérique provisoire est disponible : photo jointe, CNE, CIN, formation et QR code. Elle reste valable 30 jours au plus et cesse de l'être dès que la carte définitive est prête.

**QR code anti-falsification.** Chaque document délivré porte un QR code qui renvoie à `verifier.html`, une page publique. Le code de vérification est un HMAC du contenu du document : toute modification de la demande après délivrance fait apparaître le document comme non authentifié. La page affiche le titulaire (CNE partiellement masqué), la date, le signataire et les co-signataires. En production, lancez le serveur avec `--url-publique https://votre-domaine` pour que les QR codes pointent vers l'adresse officielle et non vers l'en-tête `Host` de la requête.

Le générateur de QR codes (`serveur/qr.py`, bibliothèque standard) a été contrôlé module par module contre la bibliothèque segno (versions 1 à 10, 8 masques) et ses codes sont décodés par zxing.

## Administration

```powershell
python serveur/portail.py compte --email prenom.nom@usms.ac.ma --nom "Prénom Nom" --role etudiant --numero R130000999 --formation "Génie Informatique — 1re année"
python serveur/portail.py compte --email prenom.nom@usms.ma --nom "Prénom Nom" --role agent --service centrale
python serveur/portail.py mot-de-passe --email prenom.nom@usms.ac.ma
python serveur/portail.py desactiver --email prenom.nom@usms.ac.ma
python serveur/portail.py reinitialiser          # recrée les demandes de démonstration
python serveur/portail.py --sans-demo            # premier démarrage sans comptes ni données d'exemple
python serveur/portail.py --port 9000
```

Le bouton « Réinitialiser les données de démonstration » de l'accueil fonctionne pour un agent connecté, uniquement sur une installation de démonstration.

## Tests

```powershell
python serveur/test_portail.py
```

122 vérifications de bout en bout sur une base temporaire : authentification, cloisonnement entre étudiants, dépôt et validation, documents pré-signés, convention co-signée (encadrant et étudiant), carte provisoire, QR codes et détection de falsification, pièces jointes, workflow complet, notifications, profil, protections CSRF et limitation des connexions.

## Modifications apportées au front

Ajouts et corrections :

- `assets/portail.js` : le stockage localStorage est remplacé par l'API ; les écrans gardent les mêmes appels `P.*`.
- `connexion.html` (nouveau) : page de connexion dans le style du portail.
- Bouton « Se déconnecter » : profil étudiant et barre latérale du back-office.
- Section « Pièces jointes » dans le détail d'une demande (étudiant et agent).
- **Bug corrigé** (nouvelle demande) : seul le nom du justificatif était conservé, jamais le fichier. Le fichier est maintenant envoyé, et reste sélectionné même quand le formulaire se réaffiche.
- **Bug corrigé** (nouvelle demande) : après un échec d'envoi, le bouton restait bloqué.
- **Bug corrigé** (tableau de bord) : une période invalide mémorisée dans le navigateur faisait planter la page.
- **Bug corrigé** (mes demandes) : le message « Complément envoyé » s'affichait même si l'envoi échouait.
- **Bug corrigé** (mises à jour en direct) : un rafraîchissement pouvait effacer une réponse en cours de saisie. Il est maintenant différé.
- Les noms, formations et agents venant de la base sont échappés à l'affichage.

**Système de design** : couleur principale bordeaux (#8b1538), teinte rose pâle pour les mises en avant, gris clair et anthracite, cartes blanches et police sans empattement. Les jetons sont en tête de `assets/portail.css` (`--accent`, `--mint`, `--chart`…). Les écrans reprennent la maquette : accueil à deux espaces, connexion Étudiant / Agent avec « Se souvenir de moi » (session de 30 jours), étapes numérotées, barre latérale claire, graphiques bordeaux, rose et anthracite. Les anciennes chartes sont conservées dans `sauvegarde-design-avant-refonte/` (la version verte dans `assets/portail-vert.css`).

Les originaux sont dans `sauvegarde-portail-avant-serveur/`. L'ancien serveur `serveur/uniflow.py` concerne l'ancienne interface UniFlow (`sauvegarde-uniflow/`) et n'est pas utilisé par ce portail.

## Avant une mise en production

Ce serveur écoute sur 127.0.0.1. Pour de vrais utilisateurs, placez-le derrière un proxy HTTPS (option `--cookies-secure`), branchez l'envoi réel des e-mails et SMS (aujourd'hui, seules les notifications internes sont envoyées), organisez les sauvegardes de `serveur/donnees` et faites une revue de sécurité.
