# Agent de surveillance Action Logement

Surveille automatiquement les nouvelles offres de [logement-actionlogement.fr/search](https://logement-actionlogement.fr/search)
correspondant à vos critères et vous envoie une notification **Telegram** dès qu'une nouvelle annonce apparaît.

## Fonctionnement

1. Un navigateur Chromium headless (Playwright) charge le site, ce qui permet de passer la protection Cloudflare.
2. L'agent se connecte à votre compte (Auth0 : identifiant puis mot de passe). La session (cookies et tokens Auth0 avec refresh token) est enregistrée dans `data/session_state.json`, puis réutilisée entre les cycles et après un redémarrage.
3. À chaque cycle (toutes les 5 minutes par défaut, avec un léger décalage aléatoire), l'agent appelle l'API de recherche du site (`/demands/offers-overview`) avec vos filtres. Les résultats sont triés par date et paginés.
4. Les annonces sont comparées à la base SQLite `data/offers.sqlite3`. Chaque nouvelle annonce n'est notifiée qu'une seule fois. Si l'envoi échoue, il est retenté au cycle suivant.
5. Robustesse :
   - Si la session expire (token périmé ou HTTP 401), l'agent se reconnecte automatiquement.
   - En cas d'erreur réseau, Cloudflare ou 5xx, il réessaie avec un délai croissant (backoff exponentiel) et redémarre le navigateur tous les 3 échecs.
   - Après 5 échecs consécutifs, il vous envoie une alerte Telegram, puis un message quand le fonctionnement est rétabli.
   - Si les identifiants sont refusés, il réessaie au plus toutes les 15 minutes pour ne pas bloquer le compte.

Lors du **premier lancement**, les annonces déjà en ligne sont enregistrées sans notification, pour éviter un flot de messages. Vous recevez seulement un message de confirmation. Pour être notifié aussi de ces annonces existantes, mettez `NOTIFY_ON_FIRST_RUN=true`.

## Installation

```bash
cd action_logement_monitor
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m playwright install chromium   # + `install-deps chromium` si besoin (root)
cp .env.example .env    # puis éditez .env
chmod 600 .env
```

## Configuration (`.env`)

| Variable | Description |
|---|---|
| `AL_EMAIL`, `AL_PASSWORD` | Identifiants du compte |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID` | Bot créé via @BotFather + votre chat id |
| `SEARCH_MUNICIPALITIES` | Communes séparées par des virgules : `Lyon`, `92100`, `insee:69123` (vide = toute la France) |
| `SEARCH_RADIUS_KM` | Rayon autour des communes (défaut 5) |
| `SEARCH_MAX_RENT` | Loyer max CC |
| `SEARCH_TYPOLOGIES` | `C,T1,T2,T3,T4,T5,T6` |
| `SEARCH_PRODUCTS` | `PERN` (location classique) et/ou `TEMP` (location courte durée) |
| `FILTER_MIN_SURFACE` | Surface minimale (filtre appliqué par l'agent) |
| `USE_CONNECTED_SEARCH` | `true` = recherche connectée (selon votre éligibilité) |
| `CHECK_INTERVAL_SECONDS` | Intervalle entre deux vérifications (défaut 300, minimum 60) |
| `NOTIFY_ON_FIRST_RUN` | Notifier aussi les annonces déjà présentes au 1er lancement |
| `HEADLESS` | `false` pour voir le navigateur |

## Utilisation

```bash
.venv/bin/python -m al_monitor --test-telegram   # vérifier la notification Telegram
.venv/bin/python -m al_monitor --once            # une seule vérification
.venv/bin/python -m al_monitor                   # surveillance continue
.venv/bin/python -m al_monitor --setup           # connexion manuelle (captcha / MFA) dans un navigateur visible
```

Logs : `data/monitor.log`. En cas d'échec de connexion ou de blocage, des captures d'écran sont enregistrées dans `data/debug/`.

### Lancement en service (systemd utilisateur)

```ini
# ~/.config/systemd/user/al-monitor.service
[Unit]
Description=Action Logement monitor
After=network-online.target

[Service]
WorkingDirectory=%h/PycharmProjects/test/action_logement_monitor
ExecStart=%h/PycharmProjects/test/action_logement_monitor/.venv/bin/python -m al_monitor
Restart=always
RestartSec=30

[Install]
WantedBy=default.target
```

```bash
systemctl --user daemon-reload && systemctl --user enable --now al-monitor
loginctl enable-linger $USER   # pour que le service tourne sans session ouverte
```

## Déploiement gratuit avec GitHub Actions (sans serveur)

Le workflow `.github/workflows/monitor.yml` vérifie les offres **toutes les 5 min entre 7h30 et 21h (heure de Paris)**.
Le dépôt doit être **public** (minutes Actions illimitées). Aucune donnée personnelle n'y figure :

- toute la configuration (identifiants, Telegram, critères) est dans le secret `AL_ENV` ;
- la base des offres et la session sont chiffrées (AES-256, clé `STATE_KEY`) avant d'être mises en cache ;
- les journaux publics sont en niveau `WARNING` (ni annonces ni critères affichés).

1. Créez un **dépôt public** sur votre compte GitHub personnel (ex. `al-monitor`), sans README.
2. Envoyez-y ce dossier (sans `.env` ni `data/`, déjà exclus par `.gitignore`).
3. **Settings → Secrets and variables → Actions → New repository secret** :
   - `AL_ENV` : collez tout le contenu de votre fichier `.env` ;
   - `STATE_KEY` : une longue phrase secrète de votre choix (ne la partagez nulle part).
4. Onglet **Actions** → « Surveillance Action Logement » → **Run workflow** pour un premier test.

Pour modifier les critères, mettez à jour le secret `AL_ENV`.
Remarques : GitHub retarde souvent les exécutions planifiées (intervalle réel 5 à 15 min) et les désactive
après 60 jours sans activité sur le dépôt (« Enable workflow » pour réactiver). Après 3 échecs consécutifs,
une alerte Telegram est envoyée. Pour une régularité stricte, un petit VPS (ex. Hetzner) reste plus fiable.

## Tests

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m pytest
```

Les tests de bout en bout simulent le site (connexion Auth0, API paginée, expiration de session) sur un serveur local.

## Remarques

- Gardez un intervalle raisonnable (≥ 5 min) pour respecter le site et ses conditions d'utilisation.
- `.env` et `data/` contiennent des secrets (mot de passe, tokens) : ne les committez pas (voir `.gitignore`).

 
