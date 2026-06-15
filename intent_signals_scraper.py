import os
import json
import io
import time
import requests
import re
from datetime import datetime
from urllib.parse import urlparse
from playwright.sync_api import sync_playwright
from bs4 import BeautifulSoup
from dotenv import load_dotenv
from fake_useragent import UserAgent
from difflib import SequenceMatcher

# Importation du client OpenAI et HTTPX (Spécifique Token Factory ESPRIT)
import httpx
from openai import OpenAI

load_dotenv()

PROMPT_SYSTEME_INTENT_SIGNALS = """
RÔLE :
Tu es un agent d'intelligence commerciale spécialisé dans le tracking et l'extraction de signaux d'intention d'achat et de croissance (Intent Signals) récents et actifs.

MISSION :
Analyse le texte scrapé issu du site web d'une entreprise afin d'identifier et structurer les signaux d'intention clés :
- Offres d'emploi en cours (Job Offers / Openings)
- Actualités et communiqués de presse (News / Press Releases)
- Événements stratégiques (Partenariats, lancements de produits, expansions géographiques)

ATTENTION CRITIQUE SUR LES FILTRES (RÉCENCE & GÉOGRAPHIE) :
1. FILTRAGE DE RÉCENCE (FRAÎCHEUR DES DONNÉES) : Une "DATE ACTUELLE DE RÉFÉRENCE" te sera fournie dans le prompt utilisateur. Tu dois impérativement ignorer les signaux obsolètes, archivés, ou datant des années antérieures à l'année de référence. Priorise uniquement les éléments actifs, récents ou de l'année en cours.
2. DISPONIBILITÉ DES OFFRES D'EMPLOI : Ne retiens que les opportunités encore en cours et prêtes à recevoir des postulants.
3. EXPERTISE GÉOGRAPHIQUE STRICTE SUR LES JOBS : Si un "PAYS CIBLE" est fourni, tu es l'unique responsable du filtrage. Tu dois utiliser tes connaissances géographiques internes pour analyser chaque ville mentionnée.
   - Si la ville appartient RÉELLEMENT au pays cible (ex: Paris pour la France, Sfax pour la Tunisie), extrait l'offre et normalise le champ location : "Nom Ville, Nom Pays".
   - ⚠️ INTERDICTION ABSOLUE : Si la ville est dans un autre pays (ex: Diegem ou Ghent sont en Belgique, Kyiv est en Ukraine), tu as l'ORDRE STRICT d'ignorer complètement l'offre. Ne force JAMAIS l'ajout du pays cible à une ville étrangère.
   - Les offres "Remote" ou "Télétravail" globales peuvent être conservées.
4. SCORING DE CONFIANCE ET CITATION : Pour chaque champ ou objet extrait, génère :
   - "value" ou "title" : la donnée textuelle identifiée.
   - "confidence" : un score entre 0.0 et 1.0.
   - "source" : la citation TEXTUELLE EXACTE tirée du texte scrapé servant de preuve. Ne mets jamais de phrases génériques comme "Job search results".

RÈGLES DE SORTIE :
- Réponds UNIQUEMENT avec du JSON valide.
- N'ajoute aucune explication avant ou après le JSON.
- Si un élément ou un bloc n'est pas trouvé, renvoie un tableau vide [] ou la valeur null.

STRUCTURE DE SORTIE ATTENDUE :
{
  "intent_summary": {
    "hiring_dynamic": { "value": "High / Medium / Low / Stable", "confidence": 0.8, "source": "phrase exacte" },
    "growth_signals_detected": { "value": "Description globale des signaux détectés", "confidence": 0.8, "source": "phrase exacte" }
  },
  "job_offers": [
    {
      "title": { "value": "Intitulé du poste", "confidence": 0.9, "source": "phrase exacte" },
      "location": { "value": "Ville, Pays ou Remote", "confidence": 0.9, "source": "phrase exacte" },
      "department": { "value": "Engineering, Sales, RH, etc.", "confidence": 0.7, "source": "phrase exacte" }
    }
  ],
  "news_articles": [
    {
      "title": { "value": "Titre de l'article ou de la news", "confidence": 0.9, "source": "phrase exacte" },
      "date": { "value": "Date mentionnée", "confidence": 0.8, "source": "phrase exacte" },
      "summary": { "value": "Résumé succinct de l'annonce", "confidence": 0.8, "source": "phrase exacte" }
    }
  ],
  "strategic_events": [
    {
      "type": { "value": "Partnership / Product Launch / Acquisition / Funding", "confidence": 0.9, "source": "phrase exacte" },
      "description": { "value": "Détails de l'événement", "confidence": 0.8, "source": "phrase exacte" }
    }
  ]
}
"""

class IntentSignalsScraper:
    def __init__(self, output_dir="intent_signals_data"):
        self.output_dir = output_dir
        
        # Configuration avec timeout adapté pour le serveur local
        connexion_timeout = httpx.Timeout(90.0, connect=5.0)
        self.http_client = httpx.Client(verify=False, timeout=connexion_timeout)
        
        # Initialisation du client OpenAI configuré pour l'infrastructure locale
        self.client = OpenAI(
            api_key=os.getenv("ESPRIT_LLM_API_KEY", "sk-83d910e10b1e44658ea00d57a407ecac"),
            base_url="https://tokenfactory.esprit.tn/api",
            http_client=self.http_client
        )
        
        self.model_name = "hosted_vllm/Llama-3.1-70B-Instruct"
        self.ua = UserAgent()

        if not os.path.exists(self.output_dir):
            os.makedirs(self.output_dir)

    def execute_with_retry(self, operation, max_retries=3, initial_delay=1.0, operation_name="Action"):
        for attempt in range(max_retries):
            try:
                return operation()
            except Exception as e:
                if attempt == max_retries - 1:
                    print(f"❌ {operation_name} a échoué après {max_retries} tentatives. Erreur finale : {e}")
                    raise e
                wait_time = initial_delay * (2 ** attempt)
                print(f"⚠️ {operation_name} échoué ({type(e).__name__}). Récurrence dans {wait_time}s ({attempt + 1}/{max_retries})...")
                time.sleep(wait_time)

    def safe_generate_content(self, system_prompt, user_prompt, temperature=0.1):
        try:
            response = self.client.chat.completions.create(
                model=self.model_name,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt}
                ],
                temperature=temperature,
                max_tokens=4000
            )
            raw_text = response.choices[0].message.content.strip()
            
            backtick = "```"
            if backtick in raw_text:
                parts = raw_text.split(backtick)
                if len(parts) >= 3:
                    raw_text = parts[1].replace("json", "").strip()
                else:
                    raw_text = parts[1].strip()
            return raw_text
        except Exception as e:
            print(f"❌ Erreur lors de l'appel au LLM ({self.model_name}) : {e}")
            return None

    def inject_xai_metrics(self, data_node, raw_text):
        if isinstance(data_node, dict):
            if "confidence" in data_node and "source" in data_node:
                source_str = str(data_node.get("source", ""))
                conf = float(data_node.get("confidence", 0.0))
                
                val_str = ""
                if "value" in data_node:
                    val_str = str(data_node["value"])
                elif "title" in data_node:
                    val_str = str(data_node["title"])

                is_faithful = 1 if source_str and source_str.lower().strip() in raw_text.lower() else 0
                similarity = SequenceMatcher(None, val_str.lower(), source_str.lower()).ratio()
                calibration_error = abs(conf - similarity)
                density = len(val_str) / len(source_str) if len(source_str) > 0 else 0.0

                data_node["xai_metrics"] = {
                    "faithfulness_score": is_faithful,
                    "calibration_error": round(calibration_error, 2),
                    "evidence_density": round(density, 2)
                }

            for key, value in data_node.items():
                if isinstance(value, (dict, list)):
                    self.inject_xai_metrics(value, raw_text)
                    
        elif isinstance(data_node, list):
            for item in data_node:
                self.inject_xai_metrics(item, raw_text)

        return data_node

    def smart_scroll(self, page):
        print("    ⏬ Auto-scroll dynamique (Lazy Loading des annonces)...")
        try:
            page.evaluate("""
                async () => {
                    await new Promise((resolve) => {
                        let totalHeight = 0;
                        let distance = 500;
                        let timer = setInterval(() => {
                            let scrollHeight = document.body.scrollHeight;
                            window.scrollBy(0, distance);
                            totalHeight += distance;
                            if (totalHeight >= scrollHeight - window.innerHeight || totalHeight > 8000) {
                                clearInterval(timer);
                                resolve();
                            }
                        }, 250);
                    });
                }
            """)
            page.wait_for_timeout(1000)
        except Exception as e:
            print(f"    ⚠️ Erreur de scrolling : {e}")

    def clean_html(self, html):
        soup = BeautifulSoup(html, 'html.parser')
        for tag in soup(['script', 'style', 'nav', 'footer', 'aside', 'iframe', 'noscript', 'svg', 'button', 'form', 'meta', 'link']):
            tag.decompose()

        for h in soup.find_all(['h1', 'h2', 'h3', 'h4', 'h5', 'h6']):
            level = int(h.name[1])
            h.insert_before(f"\n\n{'#' * level} ")
            h.insert_after("\n\n")

        for li in soup.find_all('li'):
            li.insert_before("\n- ")

        for p in soup.find_all('p'):
            p.insert_before("\n")
            p.insert_after("\n")

        text = soup.get_text(separator=' ')
        text = re.sub(r'[ \t]+', ' ', text)
        clean_lines = [line.strip() for line in text.splitlines() if line.strip()]
        return "\n".join(clean_lines)

    def check_missing_fields(self, data):
        if not data:
            return ["all_intent_signals"]
        missing = []
        if not data.get("job_offers") or len(data["job_offers"]) == 0:
            missing.append("job_offers")
        if not data.get("news_articles") or len(data["news_articles"]) == 0:
            missing.append("news_articles")
        return missing

    def get_targeted_links_with_ai(self, links_list, base_url, missing_fields, seen_urls, target_country=None):
        domain = urlparse(base_url).netloc
        internal_links = []

        for link in links_list:
            url = link['url']
            if domain in url and url not in seen_urls and len(link['text']) > 3:
                internal_links.append(link)

        unique_links = {v['url']: v for v in internal_links}.values()
        
        def sort_by_relevance(item):
            score = 0
            text_low = item['text'].lower()
            url_low = item['url'].lower()
            if target_country:
                c_low = target_country.lower()
                if c_low in text_low or c_low in url_low:
                    score += 10
            if "career" in url_low or "job" in url_low or "recrut" in url_low:
                score += 5
            return score

        sorted_links = sorted(unique_links, key=sort_by_relevance, reverse=True)
        sample_links = list(sorted_links)[:50]

        prompt_nav_system = "RÔLE : Routeur et agent de navigation autonome spécialisé dans le recrutement et les relations publiques corporate."
        prompt_nav_user = f"""
Sélectionne les 2 meilleures URLs parmi la liste suivante pour capturer les éléments manquants : {', '.join(missing_fields)}.

🔍 Priorités de routage :
- Pour les offres d'emploi ('job_offers') : Cherche en priorité "Careers", "Jobs", "Rejoignez-nous", "Recrutement", "Work with us"."""
        
        if target_country:
            prompt_nav_user += f" Oriente-toi spécifiquement vers les routes liées à '{target_country}'."

        prompt_nav_user += f"""
- Pour les actualités ('news_articles') : Cherche "News", "Press", "Blog", "Newsroom", "Actualités", "Media".

INPUT (JSON) :
{json.dumps(sample_links, indent=2)}

Renvoie UNIQUEMENT un tableau JSON plat contenant les URLs sélectionnées. Exemple : ["[https://site.com/careers](https://site.com/careers)", "[https://site.com/news](https://site.com/news)"]
"""
        print(f"🧠 [Agentic Navigation] Analyse des routes vers les hubs d'intentions : {missing_fields}...")
        raw_json = self.safe_generate_content(prompt_nav_system, prompt_nav_user, temperature=0.1)
        
        if raw_json:
            try:
                return json.loads(raw_json)
            except Exception as e:
                print(f"    ⚠️ Échec du parsing de navigation : {e}")
        return []

    def extract_intent_json(self, full_text, target_country=None):
        print("🧠 [Llama-3.1-70B] Extraction en cours du profil d'intentions commercial...")
        
        now = datetime.now()
        current_year = now.year

        user_prompt = f"📅 DATE DE RÉFÉRENCE : {now.strftime('%d %B %Y')} (Année : {current_year})\n"
        user_prompt += f"🛑 RÈGLE DE RÉCENCE STRICTE : Ignore toute actualité, événement ou offre d'emploi obsolète datant d'une année antérieure à {current_year}.\n"
        
        if target_country:
            user_prompt += (
                f"⚠️ CONTRAINTE GÉOGRAPHIQUE STRICTE : Tu es le SEUL arbitre de la localisation. Extrais EXCLUSIVEMENT les offres d'emploi (job_offers) "
                f"dont la localisation réelle se trouve dans ce pays : '{target_country}'. Vérifie rigoureusement chaque ville en utilisant tes connaissances. "
                f"Si un poste concerne un autre pays, ignore-le purement et simplement. Les actualités (news_articles) restent globales.\n\n"
            )
        
        user_prompt += f"TEXTE COLLECTÉ DURANT LE SCRAPING :\n{full_text}"
        
        raw_json = self.safe_generate_content(PROMPT_SYSTEME_INTENT_SIGNALS, user_prompt, temperature=0.1)
        
        if raw_json:
            try:
                data = json.loads(raw_json)
                return data
            except Exception as e:
                print(f"❌ Erreur fatale lors du parsing JSON de l'extraction : {e}")
                print(f"Contenu brut reçu : {raw_json[:300]}...")
        return None

    def filter_jobs_by_country_with_llm(self, job_offers, target_country):
        """
        Vérification post-extraction pour forcer le retrait des offres 
        dont la localisation ne correspond pas au pays cible.
        """
        if not job_offers or not target_country:
            return job_offers

        print(f"🌍 [LLM Verification] Audit géographique strict des offres pour le pays : {target_country}...")
        
        prompt_system = "RÔLE : Tu es un auditeur géographique intraitable. Tu ne renvoies que du JSON."
        prompt_user = f"""
PAYS CIBLE STRICT : {target_country}

Voici une liste d'offres d'emploi au format JSON extraites précédemment :
{json.dumps(job_offers, indent=2)}

MISSION :
1. Examine attentivement le champ "location" -> "value" pour chaque offre.
2. Détermine géographiquement si la ville/région indiquée appartient RÉELLEMENT au pays : {target_country}.
3. Si la localisation indique un autre pays (ex: Ukraine, Serbie, Belgique, etc.), tu DOIS SUPPRIMER l'objet complet de l'offre.
4. Conserve les offres si elles sont explicitement "Remote" sans restriction de pays.
5. Renvoie le résultat sous forme d'un tableau JSON valide des offres filtrées. Aucun texte avant ou après.
"""
        raw_json = self.safe_generate_content(prompt_system, prompt_user, temperature=0.0)
        
        if raw_json:
            try:
                filtered_jobs = json.loads(raw_json)
                print(f"    ✅ Filtrage terminé : {len(filtered_jobs)} offre(s) conservée(s) sur {len(job_offers)}.")
                return filtered_jobs
            except Exception as e:
                print(f"    ⚠️ Échec du parsing JSON lors du filtrage géographique : {e}")
                return job_offers
        return job_offers

    def scrape_and_extract_intents(self, domain, target_country=None):
        """
        Prend un nom de domaine (ex: 'talan.com' ou 'capgemini.com') en entrée,
        construit automatiquement l'URL cible et gère l'extraction.
        """
        # Normalisation : Si l'utilisateur passe une URL complète par erreur, on extrait le domaine.
        # Sinon, on construit l'URL de base.
        if domain.startswith(("http://", "https://")):
            url = domain
            domain_name = urlparse(domain).netloc
        else:
            url = f"https://{domain}"
            domain_name = domain

        # Nettoyage pour le nom de fichier final (ex: 'talan_com')
        domain_clean = domain_name.replace("www.", "").replace(".", "_")

        with sync_playwright() as p:
            print(f"🚀 Initialisation du navigateur Playwright pour le domaine : {domain_name} ({url})")
            browser = p.chromium.launch(headless=True)
            
            context = browser.new_context(
                viewport={'width': 1280, 'height': 850},
                user_agent=self.ua.random
            )
            page = context.new_page()

            try:
                def go_home():
                    return page.goto(url, wait_until="domcontentloaded", timeout=60000)

                self.execute_with_retry(go_home, operation_name=f"Navigation Accueil {url}")
                page.wait_for_timeout(2000)

                try:
                    page.click("text='Accept All'>>text='Accepter tout'", timeout=2500)
                except Exception:
                    pass

                self.smart_scroll(page)

                raw_html = page.content()
                all_links = page.locator('a').evaluate_all(
                    "list => list.map(a => ({text: a.innerText.trim(), url: a.href}))"
                )

                full_corpus = [f"--- LANDING PAGE CONTEXT : {page.title()} ---"]
                full_corpus.append(self.clean_html(raw_html))

                extracted_data = self.extract_intent_json("\n".join(full_corpus), target_country)

                missing_signals = self.check_missing_fields(extracted_data)
                seen_urls = {url}
                depth = 0
                max_depth = 2

                while missing_signals and depth < max_depth:
                    print(f"\n🔄 Boucle Autonome Intent (Step {depth+1}/{max_depth}) -> Signaux faibles : {missing_signals}")
                    targeted_routes = self.get_targeted_links_with_ai(all_links, url, missing_signals, seen_urls, target_country)

                    if not targeted_routes:
                        print("    ⚠️ Aucun itinéraire ciblé trouvé par l'IA.")
                        break

                    for route_url in targeted_routes:
                        if route_url in seen_urls:
                            continue
                        
                        print(f"🎯 Investigation de la sous-page d'intentions : {route_url}")
                        try:
                            def go_route():
                                return page.goto(route_url, wait_until="domcontentloaded", timeout=45000)
                            
                            self.execute_with_retry(go_route, max_retries=2, operation_name=f"Sous-page {route_url}")
                            page.wait_for_timeout(2000)
                            self.smart_scroll(page)

                            sub_html = page.content()
                            full_corpus.append(f"\n\n--- SUB-PAGE TARGET : {route_url} ---")
                            full_corpus.append(self.clean_html(sub_html))
                            seen_urls.add(route_url)
                        except Exception as e:
                            print(f"    ⚠️ Navigation avortée sur la route : {e}")

                    extracted_data = self.extract_intent_json("\n".join(full_corpus), target_country)
                    missing_signals = self.check_missing_fields(extracted_data)
                    depth += 1

                if extracted_data:
                    # APPEL DU FILTRE LLM POST-EXTRACTION
                    if target_country and "job_offers" in extracted_data and extracted_data["job_offers"]:
                        extracted_data["job_offers"] = self.filter_jobs_by_country_with_llm(
                            extracted_data["job_offers"], 
                            target_country
                        )

                    print("🧪 [XAI Process] Alignement des scores de calibration et fidélité de la preuve...")
                    extracted_data = self.inject_xai_metrics(extracted_data, "\n".join(full_corpus))

                json_filename = os.path.join(self.output_dir, f"{domain_clean}_INTENT_SIGNALS.json")
                
                with open(json_filename, "w", encoding="utf-8") as f:
                    json.dump(extracted_data, f, indent=4, ensure_ascii=False)
                
                print(f"\n✅ Terminé avec succès ! Données d'intention stockées dans : {json_filename}")
                return json_filename

            finally:
                browser.close()

if __name__ == "__main__":
    intent_scraper = IntentSignalsScraper()
    
    # Renseigne directement le domaine ici (sans https ni sous-pages)
    company_domain = "actia.com" 
    country_filter = "Tunisia" 
    
    intent_scraper.scrape_and_extract_intents(company_domain, target_country=country_filter)