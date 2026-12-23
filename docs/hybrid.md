# Piloter plusieurs produits avec le Foreman

Le parcours historique reste **Classic** avec dix bots et dix automatisations. Le registre
ajoute une autre façon d'installer Classic et un profil **Hybrid** facultatif. Dans Hybrid,
un périmètre de confiance d'un serveur local partage Foreman, coordinateur, gatekeeper et
release. Chaque produit a son PO. Les cinq rôles techniques sont des missions temporaires.
Aucune des commandes ci-dessous ne lance le bootstrap.

## Préparer le serveur

Utiliser une copie du kit Linux hors dépôt, Python 3.12 ou ultérieur, PyYAML, Git récent,
gh avec api --slurp et orca-ide. Les exemples sont fictifs. Lancer les commandes sur le
serveur Orca cible dans une conversation autorisée à proposer des cartes. Les adaptateurs
sélectionnent explicitement local et vérifient /etc/machine-id. Un même serveur ne doit
avoir qu'un registre par périmètre de confiance, commun aux exécutions du produit.

~~~sh
KIT=/opt/agentic-squad
export PATH="$KIT/squad:$PATH"
export SQUAD_REGISTRY=/srv/factory/registry
export SQUAD_CLONES=/srv/factory/clones
install -d -m 700 "$SQUAD_REGISTRY" "$SQUAD_CLONES"
export SQUAD_GRANT=/run/squad/cafe/foreman.json
squad --help
~~~

Le kit, les deux racines privées et les identifiants sont distincts. Aucune racine ne doit
être un lien. Le registre contient un dossier par identifiant stable de produit. Il conserve
plan.json, state.json, journal.jsonl, tickets/, memory/ et render/. Les clones ont pour chemin
SQUAD_CLONES/owner/repo. Le profil .factory reste dans le dépôt. Un changement de nom,
de serveur, d'ID GitHub, de branche ou de repoId Orca exige une réconciliation humaine.

### Droits avant usage

L'administrateur fournit, hors dépôt et hors registre, un fichier JSON privé 0600 par
produit et rôle. Dans Hybrid le chemin de chaque mission est /run/squad/PRODUIT/ROLE.json.
Le fichier contient product_id, repo (owner/repo), server (machine-id), scope, actor,
isolated (booléen) et token. Ne jamais coller le jeton dans un chat, un profil ou un plan.
Injecter le fichier au lancement par un gestionnaire de secrets ou un montage privé.

| actor | Opérations GitHub à autoriser uniquement pour le produit |
| --- | --- |
| foreman | Lecture du dépôt, écriture contents, workflows, issues et pull requests pour l'installation |
| po | Lecture contents et écriture issues |
| coordinator | Lecture actions, checks et statuts, écriture issues, contents sur factory/* et pull requests |
| gatekeeper | Lecture actions, checks et contents, écriture issues et fermeture de PR refusées |
| release | Lecture CI, écriture issues, pull requests et contents pour fusion, tag et release |

Pour une création, l'opérateur doit disposer temporairement du droit de création dans
l'organisation et d'un accès au nouveau dépôt. Réduire les droits ensuite. Respecter les
protections de branche, les revues obligatoires et les règles de l'organisation. Réserver
la fusion à release avec les règles GitHub. Les workers ne doivent avoir ni jeton ni accès
au registre, aux fichiers des autres bots ou à la configuration Git du serveur. Isoler les
commandes de test. Monter le code en lecture seule pour les deux reviewers.

**Condition de déploiement.** Le kit ne crée pas de bac à sable OS. Le fichier isolated
atteste le cloisonnement mis en place par l'opérateur. La CLI contrôle la cible, le rôle et
les fichiers voisins lisibles. Elle ne peut pas démontrer les scopes du jeton, l'isolation
du système ni les droits réels d'un agent Orca. Si tous les bots lisent les mêmes secrets
ou peuvent changer de rôle, laisser Hybrid désactivé. Ne jamais donner de session gh
globale aux bots communs. Classic historique utilise son compte gh dédié à un seul dépôt.
Le profil Classic du registre conserve ces précontrôles historiques.

## Exemple neuf

Dire au Foreman « Crée le produit cafe chez exemple-a, en privé, en Hybrid sans publication.
Montre-moi le plan avant d'agir. » Le Foreman prépare les commandes suivantes.

~~~sh
squad init cafe exemple-a/api --owner ada-exemple --scope atelier --profile hybrid --visibility private
squad plan cafe
squad apply cafe --go "$EMPREINTE_LUE_ET_APPROUVEE"
squad list
squad resume cafe
squad doctor cafe
~~~

init écrit seulement le plan local. La visibilité accepte private, public et internal si
GitHub le permet. L'organisation doit avoir la branche par défaut attendue (--branch main
par défaut). --owner est répétable et désigne les logins GitHub humains responsables.
Lire les fichiers proposés, les commandes, les bots et les autorisations. L'empreinte Go
couvre le plan complet. Ne jamais la récupérer automatiquement pour enchaîner apply.

Après accord, gh repo create initialise le README. Un commit GitHub ajoute app.py,
tests/test_app.py, la CI de pull request, le guard, les formulaires et .factory. Le test
local est python3 -m unittest discover -s tests -v. Le Foreman enregistre le clone dans
Orca et propose les cartes manquantes. Le propriétaire doit les accepter dans Orca,
vérifier le serveur et le modèle, puis reprendre. Si une réponse de création se perd,
contrôler le reçu et la cible avant toute nouvelle opération. Une création ambiguë reste
bloquée. La première carte Foreman est proposée depuis un bot d'installation autorisé.
Les bots déjà approuvés dans cards.json sont réutilisés si leur identité reste compatible.
Un nom préexistant sans reçu ou un SOUL différent bloque la procédure.

## Exemple existant

~~~sh
export SQUAD_GRANT=/run/squad/the/foreman.json
squad adopt the exemple-b/api --owner bob-exemple --scope atelier --profile hybrid --branch main --test "pytest -v" --ci tests
squad plan the
squad apply the --go "$EMPREINTE_THE"
squad resume the
squad sync the
squad doctor the
~~~

adopt lit les métadonnées et blobs GitHub sans checkout ni exécution. Le plan montre
l'inventaire, la base figée, la liste additions et le contenu des fichiers proposés.
Si un profil existe, ses commandes et conventions priment. Sinon indiquer --test.
La CI du dépôt doit déjà fournir le job Actions désigné par --ci. Un guard différent
exige une PR humaine préalable. Le kit ne remplace aucun fichier existant. Les ajouts
passent par squad/setup-the et une PR dont la fusion appartient au mainteneur. Attendre
la fusion et les cartes, puis reprendre. Le serveur doit pouvoir cloner par HTTPS.
L'application du même plan réutilise la PR, le clone, les labels, les cartes et plannings.

## Un ticket de bout en bout

Six automatisations par produit utilisent des noms préfixés par l'identifiant stable.
Les deux premières sont exécutées par le PO, les deux contrôles par le gatekeeper.
Les commandes manuelles passent par le même routage. Pour chaque commande, monter
uniquement le grant du rôle attendu et exporter SQUAD_HOME et SQUAD_GRANT comme dans
le précontrôle du plan. Voici des exemples à exécuter dans leurs contextes respectifs.

~~~sh
export SQUAD_HOME="$SQUAD_REGISTRY/cafe/render"
export SQUAD_GRANT=/run/squad/cafe/po.json
squad run cafe discovery --check
squad run cafe qualification --issue 2
squad run cafe qualification --issue 2 --submit < brief.md
~~~

Le code retour 3 indique une file vide, 1 une erreur, 0 une cible vérifiée. Le précontrôle
Orca saute les deux cas non nuls. Examiner les erreurs de run et doctor. Sans --submit,
le PO, le gatekeeper au checkpoint et release reçoivent le contexte de travail. Utiliser
le guide métier rendu, sans effectuer les écritures Classic. Le PO recherche d'abord
les doublons et collecte les preuves. Pour discovery soumettre un JSON avec title et body
ou reason. Pour qualification soumettre un brief complet et ses questions éventuelles.

Le propriétaire réagit par 👍 ou 👎 au commentaire de décision exact. Une seule réaction
autorisée est admise. Une réponse textuelle, un label et un worker_done ne suffisent pas.
La CLI conserve le commentaire, la réaction, l'auteur, les identifiants, l'étape, le sujet,
la policy, la base et la révision PR. Elle bloque une modification, un rejeu, un conflit
ou une demande de plus de sept jours. Un refus ferme le ticket et la PR associée.
Le checkpoint spec exige aussi un humain par prudence, y compris si aucun risque
supplémentaire n'est identifié. Citer toutes les règles applicables dans le bilan.

~~~sh
# gatekeeper
squad run cafe decision --issue 2
# coordinator
squad run cafe technical --issue 2
squad result cafe 2 < resultat.json
squad resume cafe --issue 2
# gatekeeper
squad run cafe checkpoint --issue 2 --submit < bilan.md
# release, après Go et activation explicite
squad run cafe publication --issue 2 --submit < notes.md
squad resume cafe --job publication --issue 2 < notes.md
~~~

Le coordinateur attend la fin effective du dispatch Orca. Il transmet le JSON du worker,
sans le reconstituer à partir de la seule notification. La mission indique les champs
obligatoires et son identifiant de tentative. Chaque writer produit un commit local.
La CLI vérifie son parent, le trailer et les fichiers avant le push vers la même PR
brouillon. Les reviewers démarrent en contexte neuf, sans commit. Le coordinateur
contrôle aussi la propreté du worktree et le SHA. Lors des retours, répondre point par
point. Les seuils de deux tours et trois tentatives déclenchent une décision humaine.

La preuve Red utilise les logs Actions du job en échec. Il faut un identifiant AC1 ou
équivalent, les valeurs attendue et obtenue distinctes et une erreur d'assertion.
Les erreurs de chargement ne comptent pas. Adapter les sorties des tests au besoin.
Si les checks sont en attente, reprendre le résultat sauvegardé après leur fin.
Le test fonctionnel, les vérifications manuelles et la revue restent nécessaires.
Le contrôle automatique de logs ne démontre pas à lui seul la qualité du test.

La publication Hybrid est inactive par défaut. --publish l'autorise dans le plan initial.
Pour modifier ce choix, soumettre un nouveau plan et attendre son Go.

~~~sh
squad sync cafe --publication on
squad sync cafe --publication on --go "$GO_PUBLICATION"
squad resume cafe
~~~

Release revérifie le Go, HEAD, la possibilité de fusion, le workflow guard et la CI,
puis publie un tag annoté sur le SHA fusionné. Un feat augmente la mineure, sinon la
correction. Aucun major automatique. Contrôler ensuite le déploiement et l'URL définis
dans le profil et informer les auteurs des retours liés. Escalader tout échec. La reprise
de publication est explicite si GitHub a déjà fermé le ticket à la fusion.

## Exploitation et retour arrière

Sauvegarder le registre complet, les SOUL, les plannings et le kit avant toute évolution.
Sauvegarder les secrets séparément. doctor compare les identités et inclut les travaux
ouverts. Les journaux du produit et de ses tickets suivent les phases et transitions.
resume ne crée aucun projet sans plan déjà approuvé. Si un dispatch est incertain, il
affiche le reçu. Vérifier la fin dans Orca, préserver le worktree et le travail non commité.
Ne jamais redémarrer à l'aveugle. Une dérive de profil, une preuve périmée ou une réponse
Orca inconnue requiert une réconciliation humaine avant une nouvelle validation.

~~~sh
squad migrate cafe-classic
squad migrate cafe-classic --go "$GO_MIGRATION"
squad resume cafe-classic
squad rollback cafe-classic
squad rollback cafe-classic --go "$GO_RETOUR"
~~~

Cette migration concerne un Classic déjà enregistré. Les installations historiques
sans inventaire approuvé ne sont pas importées automatiquement. Attendre la fin des
runs Orca avant le Go. Tant qu'un travail ou une attente humaine reste ouvert, le plan
est consultable mais la bascule est refusée. Le registre garde classic.json et les
snapshots. La bascule désactive la source avant d'activer la destination. Elle ne supprime
ni bots ni plannings. La publication Hybrid reste désactivée. Le rollback restaure les
plannings Classic sauvegardés, sans annuler les commits ou les publications GitHub.

~~~sh
SQUAD_HOME="$SQUAD_REGISTRY/cafe/render" "$KIT/squad/update.sh" check
SQUAD_HOME="$SQUAD_REGISTRY/cafe/render" "$KIT/squad/update.sh" apply "$GO_KIT"
squad sync cafe --replan
squad sync cafe --replan --go "$GO_SYNC"
squad resume cafe
SQUAD_HOME="$SQUAD_REGISTRY/cafe/render" "$KIT/squad/update.sh" rollback "$SAUVEGARDE_KIT"
~~~

Utiliser update.sh sur une installation par archive. Le check prépare une copie figée.
L'apply revalide l'empreinte et le rendu avant échange atomique Linux. KIT_FROM est
réservé aux sources locales de confiance, dont le contrôle exécute le générateur.
Un kit partagé impose de vérifier chaque produit. Renouveler les plans compatibles
après mise à jour. Pour un rollback, restaurer aussi les snapshots correspondants.
Conserver les archives de secours tant que chaque produit n'est pas réconcilié.

## Vérification hors ligne

Depuis la racine du dépôt, lancer timeout 180s bash tests/test.sh. Les tests emploient
des dossiers temporaires, Git local et des doubles Python. Ils ne mesurent ni les ACL
réelles, ni les réponses JSON d'un serveur Orca en service, ni les protections GitHub.
Les commandes Orca dépendent de la version installée. Une forme de réponse non reconnue
provoque un arrêt. Vérifier les cartes et le schéma des inventaires dans un environnement
autorisé avant toute activation réelle.
