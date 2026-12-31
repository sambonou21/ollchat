# OllChat — Conditions générales d'utilisation

Version 1.0.0 — en vigueur au 31 décembre 2026.

## 1. Objet

OllChat est un logiciel de messagerie chiffrée pour Windows 10/11 (x64) édité
par Sam Web Business Services (SWBS). Le client se connecte à un relais
WebSocket (hébergé par l'éditeur ou auto-hébergé) qui achemine les messages,
les groupes et les fichiers.

## 2. Chiffrement et confidentialité

- Les messages, clés de groupes et fichiers sont chiffrés **côté client** en
  AES-256-GCM avant tout envoi. Les clés de conversation sont dérivées par
  X25519 + HKDF-SHA256 ; les clés de groupe sont emballées séparément pour
  chaque membre.
- Le relais voit uniquement les métadonnées nécessaires au routage : compte
  émetteur, destinataire ou groupe, horodatage, taille des enveloppes.
- La clé privée d'identité reste sur le poste du client, protégée par DPAPI
  (Windows) et verrouillée par mot de passe (scrypt + AES-GCM) pour la copie
  serveur de restauration.
- L'historique local est stocké sur le poste (`%APPDATA%\OllChat`), jamais en
  clair sur le relais.

## 3. Compte

- Un nom d'utilisateur (3 à 20 caractères : `a-z`, `0-9`, `_`, `.`, `-`) et un
  mot de passe (8 caractères minimum) sont requis.
- L'ajout de contacts se fait exclusivement par code ami `SWBS-XXXX-XXXX`.
  Aucun annuaire public n'est exposé.
- La suppression du compte efface le compte et ses données côté relais. Elle
  est définitive.

## 4. Offres et tarifs

| | Gratuit | Pro à vie |
|---|---|---|
| Prix | 0 € | **12,99 €** paiement unique |
| Taille par fichier | 25 Mo | 2 Go |
| Stockage relais | 100 Mo | 10 Go |
| Groupes | 3 | 999 |
| Membres par groupe | 10 | 100 |
| Messages hors ligne | 7 jours | 3650 jours (10 ans) |
| Fichiers en attente | 7 jours | 30 jours |

Le Pro à vie est un paiement unique, sans abonnement ni renouvellement, lié au
compte activé. Les quotas sont appliqués par le relais.

## 5. Usage acceptable

Il est interdit d'utiliser OllChat pour porter atteinte à la sécurité ou aux
droits d'autrui, diffuser des contenus illicites, ou tenter de contourner les
quotas et mécanismes de sécurité du relais. Le client peut être utilisé avec un
relais auto-hébergé, sous la responsabilité de son exploitant.

## 6. Données et résiliation

- Le relais purge automatiquement les messages hors ligne et fichiers expirés
  selon les délais du tableau ci-dessus.
- L'utilisateur peut supprimer son compte à tout moment depuis Réglages.
- L'éditeur peut suspendre un compte en cas d'abus manifeste ou de tentative
  d'atteinte au service.

## 7. Garanties et responsabilité

Le logiciel est fourni « en l'état », sans garantie de disponibilité ni
d'absence d'erreur. L'éditeur ne saurait être tenu responsable des pertes de
données résultant d'une mauvaise utilisation, d'un mot de passe perdu (les
messages chiffrés ne peuvent pas être récupérés sans les clés) ou d'un relais
tiers.

## 8. Contact

Sam Web Business Services (SWBS) — support via le dépôt GitHub du projet.
