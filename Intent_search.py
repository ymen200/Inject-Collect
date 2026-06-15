import requests
import json
import os
from datetime import datetime

class ApolloSignalsTester:
    def __init__(self, api_key):
        self.api_key = api_key
        self.headers = {
            "Content-Type": "application/json",
            "Cache-Control": "no-cache",
            "X-Api-Key": self.api_key
        }

    def parse_date(self, date_str):
        """Helper pour parser de manière robuste les différents formats de date d'Apollo."""
        if not date_str:
            return None
        # Nettoyage des formats ISO (ex: 2026-05-14T10:00:00.000Z)
        date_clean = str(date_str).split(".")[0].replace("Z", "").replace("T", " ")
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d", "%d/%m/%Y"):
            try:
                return datetime.strptime(date_clean[:19], fmt)
            except ValueError:
                continue
        return None

    def get_organization_id(self, domain):
        """Étape 1 : Convertit le domaine en ID unique Apollo via l'enrichissement."""
        url = "https://api.apollo.io/v1/organizations/enrich"
        params = {"domain": domain}
        
        try:
            response = requests.get(url, headers=self.headers, params=params)
            if response.status_code == 200:
                org_data = response.json().get("organization", {})
                org_id = org_data.get("id")
                org_name = org_data.get("name")
                print(f"🏢 Entreprise identifiée : {org_name} ➔ ID unique : {org_id}")
                return org_id
            else:
                print(f"❌ Erreur lors de la récupération de l'ID ({response.status_code}) : {response.text}")
                return None
        except Exception as e:
            print(f"❌ Erreur de connexion durant l'enrichissement : {e}")
            return None

    def fetch_job_postings(self, organization_id):
        """Étape 2 : Interroge l'endpoint d'Apollo pour lister les jobs (GET)."""
        url = f"https://api.apollo.io/v1/organizations/{organization_id}/job_postings"
        
        try:
            response = requests.get(url, headers=self.headers)
            if response.status_code == 200:
                return response.json()
            else:
                print(f"❌ Erreur API Job Postings ({response.status_code}) : {response.text}")
                return None
        except Exception as e:
            print(f"❌ Erreur de connexion durant l'appel Job Postings : {e}")
            return None

    def fetch_news_articles(self, organization_id):
        """Étape 3 : Interroge l'endpoint de recherche d'articles de presse (POST)."""
        url = "https://api.apollo.io/v1/news_articles/search"
        
        payload = {
            "organization_ids": [organization_id],
            "per_page": 20  # Augmenté pour avoir plus de profondeur de tri
        }
        
        try:
            response = requests.post(url, headers=self.headers, json=payload)
            if response.status_code == 200:
                return response.json()
            else:
                print(f"❌ Erreur API News Articles ({response.status_code}) : {response.text}")
                return None
        except Exception as e:
            print(f"❌ Erreur de connexion durant l'appel News Articles : {e}")
            return None


# --- SCRIPT DE TEST MIXTE AVEC FILTRE DE RÉCENCE STRICT (INTENT CHAUD) ---
if __name__ == "__main__":
    # Paramètres de configuration
    APOLLO_API_KEY = "793Lz1TiwEEMf3lxegQo0w"
    target_domain = "coca-colacompany.com"
    target_country = "USA"      # Filtre géographique (Jobs uniquement)
    
    
    # Seuil maximal d'ancienneté d'un signal d'intention (en jours)
    MAX_INTENT_AGE_DAYS = 180     # Exclut les opportunités froides ou obsolètes (> 6 mois)
    
    tester = ApolloSignalsTester(api_key=APOLLO_API_KEY)
    
    print(f"⚡ [Phase 1] Recherche de l'ID pour le domaine : {target_domain}...")
    org_id = tester.get_organization_id(target_domain)
    
    if org_id:
        # --- EXTRACTION, FILTRAGE ET TRI DES OFFRES D'EMPLOI (LOCAL & RÉCENT) ---
        print(f"\n⚡ [Phase 2] Analyse des '/job_postings' (Filtre Pays: {target_country} + Récence < {MAX_INTENT_AGE_DAYS} jours)...")
        jobs_json = tester.fetch_job_postings(org_id)
        
        raw_jobs_list = []
        extracted_jobs_list = []
        
        if jobs_json:
            if "jobs" in jobs_json:
                raw_jobs_list = jobs_json["jobs"]
            elif "job_postings" in jobs_json:
                raw_jobs_list = jobs_json["job_postings"]
            elif "organization_job_postings" in jobs_json:
                raw_jobs_list = jobs_json["organization_job_postings"]
            else:
                raw_jobs_list = jobs_json if isinstance(jobs_json, list) else [jobs_json]
            
            for job in raw_jobs_list:
                # 1. Validation Géographique
                if target_country:
                    job_geo = str(job.get("location") or job.get("country") or job.get("locality") or "").lower()
                    if target_country.lower() not in job_geo:
                        continue
                
                # 2. Validation de Récence
                job_date_str = job.get("posted_at") or job.get("created_at") or job.get("updated_at")
                job_date = tester.parse_date(job_date_str)
                
                if job_date:
                    days_ago = (datetime.now() - job_date).days
                    if days_ago > MAX_INTENT_AGE_DAYS:
                        continue  # On ignore si le signal est trop ancien
                    job["_parsed_date"] = job_date
                else:
                    job["_parsed_date"] = datetime.min  # Fallback si aucune date trouvée
                
                extracted_jobs_list.append(job)
            
            # Tri chronologique inverse (du plus récent au plus ancien)
            extracted_jobs_list.sort(key=lambda x: x.get("_parsed_date", datetime.min), reverse=True)
            # Nettoyage de la clé de tri temporaire
            for j in extracted_jobs_list:
                j.pop("_parsed_date", None)

            print(f"✅ Offres d'emploi récentes retenues : {len(extracted_jobs_list)} postes sur {len(raw_jobs_list)} au total.")
        
        # --- EXTRACTION, FILTRAGE ET TRI DES ARTICLES DE PRESSE (GLOBAL & RÉCENT) ---
        print(f"\n⚡ [Phase 3] Analyse des '/news_articles/search' (Mode Récence < {MAX_INTENT_AGE_DAYS} jours)...")
        news_json = tester.fetch_news_articles(org_id)
        
        raw_news_list = []
        extracted_news_list = []
        
        if news_json:
            if "news_articles" in news_json:
                raw_news_list = news_json["news_articles"]
            elif "articles" in news_json:
                raw_news_list = news_json["articles"]
            else:
                raw_news_list = news_json if isinstance(news_json, list) else [news_json]
            
            for news in raw_news_list:
                # Validation de Récence
                news_date_str = news.get("published_at") or news.get("date") or news.get("created_at")
                news_date = tester.parse_date(news_date_str)
                
                if news_date:
                    days_ago = (datetime.now() - news_date).days
                    if days_ago > MAX_INTENT_AGE_DAYS:
                        continue  # Élimination des vieux communiqués de presse
                    news["_parsed_date"] = news_date
                else:
                    news["_parsed_date"] = datetime.min
                
                extracted_news_list.append(news)
            
            # Tri chronologique inverse (du plus récent au plus ancien)
            extracted_news_list.sort(key=lambda x: x.get("_parsed_date", datetime.min), reverse=True)
            for n in extracted_news_list:
                n.pop("_parsed_date", None)

            print(f"✅ Articles de presse récents retenus : {len(extracted_news_list)} articles sur {len(raw_news_list)} reçus.")
                
        # --- RE-STRUCTURATION ET ENREGISTREMENT ---
        combined_results = {
            "target_domain": target_domain,
            "job_country_filter": target_country if target_country else "Global",
            "max_intent_age_days": MAX_INTENT_AGE_DAYS,
            "organization_id": org_id,
            "extracted_jobs": extracted_jobs_list,
            "extracted_news": extracted_news_list
        }
        
        print("\n========================================================")
        print("💾 SAUVEGARDE DES SIGNAL INTENTIONS RÉCENTS :")
        print("========================================================")
        
        safe_domain_name = target_domain.replace(".", "_")
        output_filename = f"{safe_domain_name}_recent_intent_signals.json"
        
        try:
            with open(output_filename, "w", encoding="utf-8") as f:
                json.dump(combined_results, f, indent=4, ensure_ascii=False)
            print(f"✅ Succès ! Les signaux récents ont été triés et sauvegardés.")
            print(f"📂 Chemin du fichier : {os.path.abspath(output_filename)}")
        except Exception as e:
            print(f"❌ Erreur lors de l'écriture du fichier de sortie : {e}")

        # Bilan
        print(f"\n📊 Bilan des intentions chaudes stockées :")
        print(f" ➔ Offres d'emploi actives et récentes : {len(extracted_jobs_list)}")
        print(f" ➔ Actualités / Press Releases récentes : {len(extracted_news_list)}")

    else:
        print("❌ Impossible d'appeler les sous-endpoints sans un ID valide.")