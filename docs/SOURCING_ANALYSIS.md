# Module Sourcing — analyse (étape 0)

Lecture seule des dépôts dans `refs/sourcing/` (ignoré par git). Aucun script lancé, aucune requête envoyée à Vinted. Tout ce qui est marqué ❓ reste à prouver par un essai réel.

| Repo | Commit lu | Licence | Usage |
|---|---|---|---|
| JakobAIOdev/Vintrack-Vinted-Monitor | `5744a1a` | MIT | modèle de filtres, price watch, limites d'actions, frontière de checkout |
| Fuyucch1/Vinted-Notifications | `4e3ff4f` | **AGPL-3.0** | idées seulement, aucune ligne reprise |
| azmogoo/vinted-sniper | `ee4b0a1` | MIT | règles de flip en YAML, `watch --once` |
| Giglium/vinted_scraper | `f9a6c32` | MIT | plan B pour la recherche anonyme |
| figurophobia/vinted-mcp | `95233e4` | MIT | déjà en dépendance |

## 1. Recherche en session anonyme

**vinted-mcp : ❓ non prouvé, probablement insuffisant.**
- `Vinted.search()` appelle `edge /svc-catalogue/items` avec `search_text`, `order`, `price_from/to` et `attribute_ids[catalog|brand|status|size|color|material]` ([client.py](../refs/vinted-mcp/vinted_mcp/client.py), l. 136-190). Les filtres de notre module s'y mappent presque tous.
- `build_client(required=False)` accepte une session sans cookies, mais **rien n'amorce de cookie anonyme** : pas de visite de la page d'accueil, pas de `anon_id`, pas de jeton visiteur. Sa doc dit pourtant qu'un visiteur anonyme reçoit lui aussi un `access_token_web` sans utilisateur, et qu'un client sans cookies anti-bot reçoit un 403 HTML.
- Le client garde l'empreinte TLS Chrome (`curl_cffi`), ce qui est son point fort face à l'anti-bot.

**vinted_scraper (plan B) : amorçage anonyme présent, mais plus fragile.**
- `fetch_session()` charge la page d'accueil, lit le cookie, le jeton CSRF et l'`anon_id`, avec 3 essais et une attente entre chaque.
- Il utilise `httpx` sans empreinte TLS imitée. Son propre README signale des 403 fréquents (issue #59), et c'est pour ça qu'il lit les pages article par les balises OpenGraph (titre, description, url, image seulement).

**Proposition.** Un second client `Vinted()` de vinted-mcp, sans cookies de compte, avec l'amorçage de la page d'accueil de vinted_scraper recopié en quelques lignes **dans notre code** (MIT, avec mention). Essai : une recherche, une seule. Au moindre 401/403, **le module s'arrête** et on ne contourne pas : la veille retombe sur la session du compte à la priorité la plus basse, ou reste désactivée. C'est ta décision (voir questions).

## 2. Champs réellement donnés par une recherche

Ce que vinted-mcp garde de chaque annonce (`item_from_api`) : `id`, titre, prix, devise, `total_price` (prix avec protection), marque, état, taille, url, **une** photo, `seller_id`, `seller_login`, `favourite_count`, `view_count`, statut (réservé, fermé…).

| Besoin du prompt | Dans les résultats de recherche | Verdict |
|---|---|---|
| vendeur (id, login) | oui | ✅ |
| nombre d'avis, note, pays du vendeur | **non gardés** par `Item` ; le dict brut `user` peut en contenir | ❓ à lire sur la réponse brute |
| favoris, vues | `favourite_count`, `view_count` | ✅ lus par le code, ❓ jamais vus en réel |
| date de publication | non gardée | ❓ (le tri `newest_first` donne l'ordre, pas l'heure) |
| frais de port | non | ❌ nécessite `get_item` ou le devis de checkout |
| plusieurs photos | une seule (`photo`) | ❌ détail article requis |
| description | non | ❌ détail article requis (`get_item`, page RSC) |
| prix total acheteur | `total_price` | ✅ |

Conséquence : l'analyse des risques (avis, pays, description, nombre de photos) coûte **une requête de détail par annonce retenue**, pas par annonce vue. Le score doit donc d'abord se calculer sur les champs de la recherche, puis n'enrichir que les candidats au-dessus d'un seuil. Un essai sur la réponse brute (une page de recherche) dira ce que `user` contient vraiment.

## 3. Lien de checkout natif de Vintrack

- Le lien est construit à partir de deux identifiants que Vinted crée à la préparation :
  `https://<domaine>/checkout?purchase_id=<id>&order_id=<transaction_id>&order_type=transaction`
  (`vinted-service/internal/vinted/client.go`, l. 1227 et 1395). Il pointe sur la page de paiement de Vinted : **la personne paie elle-même**.
- Vintrack le met en cache par article pour éviter une seconde préparation. Un statut « paiement démarré » devient « résultat incertain » et la phrase affichée est : « Vérifie sur Vinted, ne relance pas ».
- ⚠️ **Ce qu'on ne reprend pas.** Pour « acheter depuis le téléphone », Vintrack envoie les cookies `datadome`, `anon_id`, `_vinted_fr_session`, `v_udt` et le jeton CSRF du navigateur vers son serveur, et rejoue le checkout **via un groupe de proxies**. Ça contredit nos interdits (proxies, réutilisation de l'empreinte du navigateur, session partagée par deux programmes). On garde seulement : l'URL ci-dessus, le cache par article et la règle « un résultat incertain n'est jamais relancé ».
- vinted-mcp propose l'achat par `checkout_prepare` (devis exact, aucun paiement) puis `checkout_pay`. Dans le serveur MCP, la confirmation est une question posée à l'utilisateur par le client (elicitation), avec un code interne que l'IA ne peut pas fournir. Hors MCP, **cette confirmation est à écrire chez nous** : retaper le total dans le Studio, ou second bouton Telegram. Si on ne peut pas la poser, on échoue et on ne paie pas.
- Limites d'actions de Vintrack à reprendre : 5 s minimum entre deux actions d'un compte, 500 tentatives par module et par jour, aucune relance automatique d'une action incertaine, pause de 15 min après un résultat incertain.

## 4. Frais acheteur et port sur vinted.fr

Vérifié sur les pages officielles ([tarifs](https://www.vinted.fr/pricelist), [protection acheteurs](https://www.vinted.fr/help/550-la-protection-acheteurs), [qui paie le port](https://www.vinted.fr/help/458-qui-paie-les-frais-de-port)) :
- Frais de protection : en général **5 % du prix + 0,70 €**, mais Vinted précise qu'ils **varient** selon l'article, le montant et le type de commande (article seul ou lot). TVA incluse, ajoutés au paiement.
- Je n'ai trouvé **aucun barème par tranche de prix**. On ne le code donc pas en dur : la source de vérité est `total_price` de la recherche (déjà avec protection) ou le devis de `checkout_prepare`. `5 % + 0,70 €` ne sert que d'estimation de repli, en config, marquée « estimé ».
- Le port est payé par l'acheteur dans la plupart des cas et dépend du transporteur et de la taille du colis : il vient du devis, pas d'une table.
- Pas de commission vendeur sur Vinted (vérifié dans nos analyses précédentes) : le champ « commission de revente » du prompt vaut 0 par défaut.

## Impact sur le plan

1. Le score de deal se fait en **deux temps** (recherche, puis détail pour les candidats), pour tenir le budget de requêtes.
2. `monitors` stocke l'URL collée **et** les filtres parsés, comme Vintrack (`price_min/max`, `catalog_ids`, `brand_ids`, `color_ids`, `status_ids`, `size_id`, pays autorisés, note et avis minimum du vendeur, mots exclus). Les filtres que l'API ne connaît pas sont appliqués en local.
3. Le Price Watch se modélise comme Vintrack : une cible par article (unique sur `(région, item_id)`), plusieurs surveillances par cible, disponibilité et prix suivis par relevé.
4. Le module SQL s'ajoute en `db/migrations/0003_sourcing.sql` : `monitors`, `listings_seen`, `deal_scores`, `alerts`, `price_watches`, `purchases`, et le lien vers `items` (statut « acheté – en transit »).
5. Le contrôle IA (étape 9) utilisera notre moteur `claude -p`, pas DeepSeek : le plafond sera en **appels par jour** comme le reste, pas en euros.
6. Les phases s'insèrent **après la phase 3** du plan existant (Studio Stock + Review) et ne décalent pas les phases 4 à 9.

## Questions pour toi
1. **Recherche anonyme.** On tente l'amorçage anonyme (un essai, arrêt au premier 403) ? Sinon la veille utilise la session du compte, ce qui l'expose davantage.
2. **Achat.** `native_link` seulement (recommandé : la phase 6), avec `assisted` plus tard en option ?
3. **Quand.** Ton prompt dit « après les phases 0 à 3 ». On garde cet ordre (phase 2 prepare d'abord) ?
