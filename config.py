"""Central environment configuration."""
import os
from dotenv import load_dotenv
load_dotenv()

OPENAI_MODEL = os.getenv('OPENAI_MODEL', 'gpt-4o-mini')
EMBEDDING_MODEL = os.getenv('OPENAI_EMBEDDING_MODEL', 'text-embedding-3-small')
DATABASE_URL = os.getenv("DATABASE_URL")
EMBEDDING_DIMENSIONS = int(os.getenv('EMBEDDING_DIMENSIONS', '1536'))
DUPLICATE_THRESHOLD = float(os.getenv('RAG_DUPLICATE_THRESHOLD', '0.88'))
FACEBOOK_API_VERSION = os.getenv('FACEBOOK_API_VERSION', 'v26.0')
# Estimated USD per 1M tokens. Set these to the current model rates in your account.
INPUT_USD_PER_1M = float(os.getenv('INPUT_USD_PER_1M', '0.15'))



OUTPUT_USD_PER_1M = float(os.getenv('OUTPUT_USD_PER_1M', '0.60'))
LOG_LEVEL = os.getenv('LOG_LEVEL', 'INFO')
