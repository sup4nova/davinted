# Étape 0 — Analyse des références

Clones en lecture seule dans `refs/` (exclu de git), aucun script exécuté. Analyse du 2026-12-04.

| Repo | Commit lu | Licence vérifiée |
|---|---|---|
| figurophobia/vinted-mcp | `95233e4` (v0.2.0) | MIT |
| StefanoPisciotta/vinted-automation | `c8d76eb` | MIT |
| MarkTradeink/vinted-uploader | `da41c6b` | **aucun fichier LICENSE** → idées seulement |
| gadominas/Vintly | `684ec7d` (HEAD `dd0106a` ne change que le site promo) | MIT |

Légende : ✅ vu dans le code · ⚠️ écart avec le tableau du prompt · ❓ non vérifiable hors ligne, à mesurer en réel.

---

## 1. vinted-mcp — la dépendance

**Ce qu'on utilise.** La classe `Vinted` (`client.py`) et ses fonctions, pas le serveur MCP. Elle parle à
deux hôtes : `www.vinted.<tld>/api/v2` (« core ») et `api.vinted.<tld>` (« edge »). Le transport `curl_cffi`
(`http.py`) gère le pacing global, les retries et le refresh sur 401. Installation :
`vinted-mcp @ git+https://github.com/figurophobia/vinted-mcp@95233e4`. Elle tire aussi `mcp>=2`, `curl_cffi`,
`cryptography` et `secretstorage`. Playwright n'est requis que pour `login --wizard`, donc seulement sur le PC.

**⚠️ Les noms du prompt sont des outils MCP, pas des méthodes Python.** Voici les équivalents directs dans le client.

| Nom dans le prompt | Ce qu'on appelle réellement |
|---|---|
| `my_items` | `Vinted.user_items(my_id, page, per_page≤96)` (wardrobe brut) |
| `sales` | `Vinted.orders("sold", status, page)` → `/my_orders` brut, sans modèle typé |
| `get_item` | `Vinted.item(id)` → parse la page HTML de l'annonce (pas d'endpoint JSON) |
| `publish(draft=True)` / `publish_draft` | ✅ `Vinted.publish(...)`, `Vinted.publish_draft(id)` |
| `relist_item` | `automation.relist(v, id, photo_paths=...)` |
| `message_all_likers` | `Vinted.message_likers(...)` / `offer_to_liker(...)` |
| `set_bundle_discounts` | ✅ `Vinted.set_bundle_discounts(enabled, {2: 5, 3: 10})` |

**Points relevés dans le code**
- ⚠️ **Pagination.** L'outil MCP `my_items` ne lit qu'une page. `message_likers` et `item_stats` ne regardent que les 96 premières annonces. À 100 annonces par jour, c'est faux dès le 2ᵉ jour : on pagine nous-mêmes.
- ⚠️ **Le modèle `Item` jette des champs.** `created_at`, `catalog_id`, `brand_id` et `size_id` sont perdus. On stocke le JSON brut de `user_items` et `search`.
- ⚠️ **« Qui a mis en favori » n'existe pas dans l'API.** La liste est reconstruite à partir des notifications (`entry_type` 20, 5 pages × 50 maximum). Seuls les likes récents sont visibles.
- ⚠️ **Pas de vues journalières.** `bumps/stats` ne répond que pour les annonces boostées (payant), sinon 404. Les vues à 24 h et 72 h viendront donc de nos propres snapshots.
- ⚠️ **Le coupe-circuit ne voit pas tout.** Le transport réessaie en silence les GET en 429/502/503/504, jusqu'à 3 fois. Pour s'arrêter « au premier 429 », on passe à `Vinted(transport=...)` une sous-classe de `Transport` qui observe chaque statut brut. C'est prévu par le constructeur, sans fork.
- ✅ Les écritures ne sont jamais réessayées. Une écriture coupée en vol lève `UnknownOutcomeError`, que l'on traite comme « peut-être publiée ».
- ✅ Le pacing de 0,6 s (`VINTED_RATE_PACE`) est un verrou au niveau du module. Il est donc partagé par tous les clients du processus, ce qui donne un pacing global. Notre file ajoute par-dessus les délais « humains ».
- ✅ Le client n'est pas thread-safe (« not designed for concurrent use »). Notre file unique tombe juste.
- ✅ **Doublons.** Vinted supprime une annonce vue comme doublon d'une annonce en ligne, et des récidives peuvent restreindre la publication. `relist` supprime d'abord, attend la disparition (180 s maximum) puis republie. De nouvelles photos sont recommandées.
- ✅ **Session.** Le wizard crée une session propre à la bibliothèque, avec un refresh token d'environ 7 jours, rotatif. Rejouer un ancien token révoque toute la session. Le client réécrit `session.json` après chaque refresh, donc `/data` doit être inscriptible. **Une fois le fichier copié sur le serveur, il ne doit plus servir sur le PC.**
- ⚠️ **À savoir avant de valider.** Le transport passe Cloudflare/DataDome en imitant l'empreinte TLS de Chrome (`curl_cffi`), et le wizard lance Chromium avec `AutomationControlled` désactivé. C'est le fonctionnement de base de la dépendance, pas un ajout de notre part. On n'ajoute aucun autre contournement et on s'arrête à la première réponse anti-bot. Le README rappelle que l'outil est non officiel et doit rester dans les conditions de Vinted : le compte reste exposé à une restriction.
- Restes espagnols sans impact : le fuseau `Europe/Madrid` dans `item_stats` et les messages de `negotiate`.

---

## 2. vinted-automation — patterns de robustesse

- ✅ **Machine à états** (`models.Stage`) : `DETECTED → RECOGNIZING → ASKING → PRICING → AWAITING_APPROVAL → UPLOADING → ONLINE | REJECTED | FAILED`. Les transitions sont dans `pipeline.py`, un seul article à la fois.
- ✅ **Persistance atomique.** Un fichier JSON écrit en tmp puis `replace`, après chaque transition. Chez nous, ce rôle revient aux transactions PostgreSQL.
- ⚠️ **`_recover_stale` est dans `bot.py`, pas dans le pipeline.** Il fait `UPLOADING → AWAITING_APPROVAL` et `RECOGNIZING/PRICING → DETECTED` **sans rien vérifier côté Vinted**. C'est sans risque chez eux, parce que c'est l'humain qui clique sur Publier. Chez nous, la vérification via `user_items` est indispensable.
- ✅ **« Verbatim ou vide ».** `choose_category_result` et `choose_attribute_option` demandent `{"choice": "<copié EXACTEMENT ou \"\">"}`, puis le code revérifie que le choix est bien dans la liste. Mais c'est **un appel LLM par champ**. Nous faisons un seul appel avec des IDs, et la même vérification d'appartenance.
- ⚠️ **La decision trace ne correspond pas à notre usage.** Elle enregistre ce que l'IA a vu et choisi dans le formulaire navigateur. Puis `analyze_listing` (un appel LLM par article en mode `improve`) en tire des « learnings ». Le feedback libre de l'opérateur est ajouté tel quel. Notre version est plus économe : la trace est le **diff entre la proposition IA et ma correction**, et `learn` condense ces diffs par lot.
- ✅ **Learnings.** Dédoublonnage par chaîne exacte, injection des 30 dernières puces dans la limite de 2 000 caractères, mais le fichier lui-même n'est pas plafonné. Chez nous, la limite est `learnings_max`, et le fichier est réécrit par `learn`.
- ✅ **Dégradation gracieuse** partout : un échec de pricing renvoie `None`, et un échec d'analyse ne casse jamais le run.
- ⚠️ **Telegram** sert d'interface complète (python-telegram-bot). Pour de simples notifications, un `POST sendMessage` via httpx suffit.
- Aucune suite de tests. Le code est très lié à l'italien et à vinted.it.

---

## 3. vinted-uploader — idées seulement (aucune ligne copiée)

- ✅ **Manifest** : SHA-256, dimensions et erreur de décodage par photo. Une photo illisible doit être exclue avec une raison, jamais ignorée.
- ⚠️ **Leurs IDs photo ne sont pas vraiment stables.** `P0001…` suit l'ordre des fichiers triés, donc l'ID n'est « stable que pour ce scan ». Chez nous, l'ID dérive du SHA-256, ce qui le rend stable entre scans.
- ✅ **Couverture exhaustive** validée strictement : chaque photo est assignée une fois ou exclue une fois avec une raison, et une photo de défaut n'est jamais exclue.
- ⚠️ **Le regroupement n'est pas fait par une IA dans leur CLI.** C'est un humain ou un agent qui regarde les planches contact (4 × 6 = 24 vignettes, 1440 × 1680, légende « ID + nom de fichier »).
- ✅ **Taille inconnue** : « Sin confirmar » plus une question précise. Pas d'invention de matière, de mesures ou d'authenticité.
- ✅ **Dédoublonnage entre lots** : registre des hashes, et refus d'un nom de fichier réutilisé avec un contenu différent.
- ✅ HEIC via `pillow_heif.register_heif_opener()`, optionnel.
- ⚠️ **Pas de score de confiance**, et c'est un choix assumé dans leur contrat de données. Nous gardons `confidence`, mais `NEEDS_REVIEW` repose d'abord sur des règles dures (champ vide, question en attente). Un LLM calibre mal ses propres scores.
- Ils ne retirent pas les EXIF (les originaux restent intacts). Chez nous, le retrait EXIF/GPS se fait sur les dérivés.

---

## 4. Vintly — UX et économie d'IA

- ⚠️ **Le tri envoie jusqu'à 24 vignettes en images séparées** dans un appel, avec la consigne « every photo number appears exactly once ». Les photos oubliées sont mises dans un groupe final, et il n'y a pas d'exclusion motivée. Le principe est repris, mais pas ce repli.
- ✅ **Prix.** `fairPrice(mid, belowPct=20 par défaut, round=1, min=2)`. Le prix Vinted est demandé **après** que l'IA a choisi la marque et l'état, puis l'estimation IA sert de repli. Leur « mid » est la médiane de tous les nombres trouvés dans la réponse, une heuristique. vinted-mcp lit le vrai `price_suggestion.midpoint`.
- ⚠️ **« Fix with AI » coûte jusqu'à 3 appels.** `explainErr` en fait un, puis `aiFix` jusqu'à 2 rounds, avec toutes les listes d'options (160 maximum par champ). Le principe de valider chaque changement contre les listes Vinted est repris. Notre version tient en un seul appel, limité aux champs en erreur.
- ✅ **Parseur d'erreurs `vProblems`** : `errors` en tableau **ou** en objet, imbriqué dans `payload` ou `error`, avec des libellés lisibles par champ. Nous reprenons cette robustesse de lecture.
- ✅ **Tokens** comptés par fournisseur × modèle × fonction × jour, à partir de l'`usage` renvoyé par l'API.
- ✅ **Annulation** : compte à rebours de 3 s après Publier. Chez nous, l'équivalent est « annuler tant que l'article n'est pas `PUBLISHING` », puisque le délai entre deux publications est de 4 à 10 min.
- ✅ **À ne pas reprendre** : stickers (`"all"` par défaut), badge QR (activé par défaut), photos studio IA, détourage, télémétrie PostHog, et l'accès Vinted via une WebView iOS.
- ✅ Le wardrobe est lu en 5 pages × 96 avec `view_count` et `favourite_count`, ce qui corrobore le point 4 ci-dessous.

---

## Réponses aux 4 questions

**1. Ce que renvoie `listing_from_photos`, et `VINTED_DOMAIN=fr`.** Elle renvoie :

```text
upload_session_id, photo_ids,
category_candidates[{id,title,path,leaf}], category{...},
suggested{prefill_brand, brands, colors, dynamic_attributes, models, prefill_model, isbn},   # si non vides
required_attributes[{code, title, options[{id,title}] ≤ 60}],
package_sizes[{id,title}],
brand{id,title}                         # seulement si `brand=` est passé
price{vinted_recommendation{minimum,midpoint,maximum}, similar_sold[≤10],
      active_listings{query,count,p25,median,p75}}   # active_listings seulement si `title=` est passé
```

Plusieurs limites comptent pour notre usage :
- ⚠️ Elle télécharge **tout l'arbre des catégories à chaque appel**, soit une grosse requête de plus par article.
- ⚠️ Les options sont tronquées à 60, ce qui est risqué pour les tailles.
- ⚠️ Seuls les attributs **obligatoires** sont renvoyés.
- ⚠️ Appelée sans marque ni état, la reco de prix est générique.
- ⚠️ Tout échec autre que l'upload d'une photo est omis en silence.

**Recommandation :** écrire notre propre `enrich.py` avec les méthodes publiques du client, sur les mêmes endpoints. On garde un cache du catalogue, des attributs et des tailles de colis par catégorie, sans troncature. On ajoute un second appel de prix (`item_price_suggestions` + `similar_sold`, zéro token) **après** le LLM, une fois la marque et l'état connus, comme Vintly.

Pour **fr**, le code le prend en charge : `fr-FR`, EUR, `www.vinted.fr` et `api.vinted.fr`, et la session porte son domaine. ❓ En revanche, tous les endpoints ont été capturés sur vinted.es. Il n'existe aucune preuve live sur .fr, ni que la constante CSRF y soit la même. À vérifier en premier en phase 1 : `session check`, puis une recherche et un `upload_attributes` en lecture seule.

**2. Durée de vie de `photo_ids` / `upload_session_id`.** ❓ Ce n'est documenté ni testé nulle part. Vintly dit seulement « temporary until the item is posted ».

**Décision proposée.** Au moment de `prepare`, on n'uploade que la photo principale. Cela suffit aux suggestions de catégorie et de prix, et c'est ce que fait Vintly. Au moment de `publish`, on réuploade toutes les photos dans une **nouvelle** session d'upload. Cela coûte N uploads au lieu de N + N. On mesurera la durée réelle sur un brouillon de test (réutilisation à 1 h, 24 h et 72 h) avant d'envisager de réutiliser les IDs.

**3. Forme des erreurs de `publish`.** `publish` renvoie une `Response` et ne lève rien. Le core répond `{"code": 99, "message", "message_code": "validation_error", "errors": [{"field", "value"}]}`. L'edge répond `{"code": "INVALID_INPUT", "message"}`. `Response.ok` vaut faux dès que `code ≠ 0`, même en HTTP 200, et `error_reason` aplatit le tout. On distingue quatre cas :
- `Response.blocked` : un 403 HTML, c'est-à-dire l'anti-bot, donc coupe-circuit ;
- 401 après refresh : coupe-circuit ;
- 403 `access_denied` : annonce en revue ;
- `UnknownOutcomeError` : écriture coupée en vol, donc vérification via `user_items` avant toute nouvelle tentative.

❓ Aucun exemple réel d'erreur de validation n'existe dans les tests. Le premier rejet sera journalisé en brut pour calibrer le mapping champ → nos champs, avec un parseur à la `vProblems`.

**4. Champs disponibles pour l'analyse.**

| Donnée | Source | Statut |
|---|---|---|
| `view_count`, `favourite_count` de mes annonces | wardrobe brut (`user_items`) | ✅ lus par vinted-mcp **et** Vintly ; ❓ jamais vus en live par moi |
| idem dans `search` | catalogue edge | `favourite_count` probable ; ❓ `view_count` mappé s'il existe, aucune preuve qu'il soit rempli |
| flags d'état | `is_closed`, `is_reserved`, `is_hidden`, `is_draft`, `item_alert_type` | ✅ |
| ventes | `/my_orders?type=sold` | ✅ endpoint ; ❓ forme non modélisée, on stocke le brut d'abord |
| vues par jour | uniquement via les annonces boostées | ⚠️ donc nos snapshots |
| likers | notifications récentes | ⚠️ partiel |
| fermeture d'une annonce d'autrui | `item()` : 404 = supprimée, vendue **ou** en revue ; sinon ld+json `availability` | ⚠️ « vendu » reste une inférence, comme prévu |

**Recherche anonyme.** `search()` n'exige pas de session, mais vinted-mcp n'amorce aucun cookie anonyme. Son README indique qu'un client sans cookies anti-bot reçoit un 403. vinted-automation fait de l'anonyme (httpx, amorçage par la page d'accueil), mais sur l'ancien endpoint `/api/v2/catalog/items`, et signale que DataDome peut bloquer. ❓ Le plan : un second `Vinted()` sans cookies, une seule recherche de test. En cas de 401 ou 403, on se replie sur la session vendeur en priorité la plus basse. Comme le pacing est commun au processus, l'anonyme ne fait pas gagner de temps. Il évite seulement d'exposer le compte vendeur.

---

## Ce que ça change au plan

1. **`enrich.py` maison** sur les méthodes du client, avec un second appel de prix après le LLM. On n'appelle pas `listing_from_photos` telle quelle.
2. **Collecte paginée** sur les données brutes. Un snapshot supplémentaire est déclenché quand une annonce passe 24 h et 72 h, pour avoir des vues à ces âges sans attendre le cycle de 3 h.
3. **Transport observé** (sous-classe de `Transport`) pour le coupe-circuit et le comptage des requêtes par type.
4. **Booster « offre aux intéressés »** limité aux likes encore visibles dans les notifications.
5. **Le modèle LLM par défaut voit-il les images ?** Plusieurs sources tierces indiquent que `deepseek-flash` (V4.1-Flash) accepte des images depuis septembre 2026, avec environ 384 tokens par image. ❓ Il reste à confirmer sur la doc officielle de DeepSeek. Ce plafond par image pose une question pour le mode vrac. Une planche de 24 vignettes en une seule image pourrait être trop compressée pour regrouper correctement. 24 vignettes séparées coûteraient environ 9 000 tokens. On mesurera les deux en phase 1 sur un vrai lot.

---

## Plan de fichiers

```text
.
├── README.md                      # usage, commandes, rappel des interdits
├── config.example.yaml            # tous les {{réglages}} du prompt
├── .env.example                   # LLM_*, CORE_TOKEN, DATABASE_URL, TELEGRAM_*, STUDIO_PASSWORD_HASH
├── docs/  ANALYSIS.md · ARCHITECTURE.md · PROXMOX.md
├── db/
│   ├── migrations/0001_core.sql   # items, photos, events, llm_usage, decision_trace
│   ├── migrations/0002_collect.sql# listing_snapshots, sales, market_snapshots, market_listings, vinted_requests
│   ├── migrations/0003_studio.sql # stock, saved_searches, keywords, experiments, booster_rules, actions
│   ├── migrations/0004_views.sql  # vues matérialisées (perf, cohortes, marché)
│   └── migrate.py                 # applique le SQL versionné (table schema_migrations)
├── core/                          # Python 3.12, uv
│   ├── pyproject.toml             # vinted-mcp épinglé @95233e4
│   ├── src/autolister/
│   │   ├── cli.py                 # intake, prepare, review, publish, status, learn, session check, serve
│   │   ├── config.py · db.py · models.py      # pydantic settings, SQLAlchemy, schémas
│   │   ├── pipeline.py            # SEUL endroit des transitions + recover_stale
│   │   ├── intake/  manifest.py · derive.py · contact_sheet.py · notes.py · grouping.py
│   │   ├── vinted/  queue.py      # file unique à priorités + pacing humain + quotas
│   │   │            transport.py  # Transport observé → coupe-circuit, compteurs
│   │   │            breaker.py · session.py · enrich.py · errors.py
│   │   ├── llm/     client.py     # compatible OpenAI, usage → llm_usage, budget journalier
│   │   │            prompts.py · schemas.py · describe.py · group.py · fix.py
│   │   ├── pricing.py · learn.py · notify.py
│   │   ├── workers/ intake.py · prepare.py · publish.py · collect.py · actions.py
│   │   └── api/     app.py        # FastAPI interne, token : /items, /actions/*, /status
│   └── tests/                     # pipeline, recover, couverture, schemas LLM, prix, horaires, breaker
├── studio/
│   ├── api/  src/{server.ts, auth.ts, db/schema.ts (drizzle, lu depuis db/), core-client.ts,
│   │          routes/{stock,review,performance,market,keywords,lab,booster,health}.ts,
│   │          stats/{attractiveness,keywords,abtest,regression}.ts, booster/rules.ts}
│   │          tests/*.test.ts (vitest)
│   └── web/  src/{views/{Stock,Review,Performance,Market,Keywords,Lab,Booster,Health}.vue,
│              stores/, components/}  e2e/review.spec.ts (Playwright, base de fixtures)
└── deploy/   docker-compose.yml · core.Dockerfile · studio-api.Dockerfile · web.Dockerfile
              Caddyfile · backup.sh
```

## Décisions à prendre avant la phase 1

1. **Emplacement.** Ce dossier contient déjà l'ancien uploader Puppeteer (`davinted`, branche `main`). Je propose une branche `autolister`, avec l'ancien code déplacé dans `legacy/` par `git mv` pour garder l'historique. L'autre option est un dossier vierge séparé.
2. **`enrich.py` maison** au lieu de `listing_from_photos` telle quelle. Recommandé.
3. **Photos** : on uploade seulement la principale à la préparation, et on réuploade tout à la publication. Recommandé jusqu'à mesure.
4. **Transport TLS imité de la dépendance** : on l'accepte en connaissance de cause, sans rien ajouter.
5. **Mode vrac** : planche contact ou vignettes séparées, à trancher après mesure en phase 1.
