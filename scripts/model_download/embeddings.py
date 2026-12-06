"""The sentence-transformers model download group."""

import logging
from pathlib import Path

from model_download.ui import print_error, print_header, print_info, print_success

logger = logging.getLogger(__name__)


def download_sentence_transformers():
    """Download sentence-transformers model for semantic search"""
    print_header('Downloading Sentence-Transformers Model')

    try:
        from sentence_transformers import SentenceTransformer

        # The full repo id the cache directory is keyed on; the bare name resolves to the same repo.
        model_name = 'sentence-transformers/all-MiniLM-L6-v2'
        cache_path = Path.home() / '.cache' / 'sentence-transformers'
        cache_path.mkdir(parents=True, exist_ok=True)

        print_info(f'Model: {model_name}')
        print_info(f'Cache path: {cache_path}')
        print_info('Loading sentence-transformers model (this will download if needed)...')

        # Load model (will download to cache if not present)
        model = SentenceTransformer(model_name, cache_folder=str(cache_path))

        # Test the model with a sample text to ensure it works
        test_embedding = model.encode('This is a test sentence.')
        print_info(f'  Embedding dimension: {len(test_embedding)}')

        print_success(f"Sentence-transformers model '{model_name}' downloaded successfully")

        # Clean up
        del model

        return {
            'sentence_transformers': {
                'model': model_name,
                'path': str(cache_path),
                'dimension': len(test_embedding),
                'status': 'downloaded',
            }
        }

    except Exception as e:  # group boundary: recorded as status=failed, download-models.py exits 1
        logger.exception('sentence-transformers download failed')
        print_error(f'Failed to download sentence-transformers model: {e}')
        return {'sentence_transformers': {'status': 'failed', 'error': str(e)}}
