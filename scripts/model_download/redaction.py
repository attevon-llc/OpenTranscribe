"""The content-redaction model download group."""

import logging
import os

import httpx

from model_download.ui import print_error, print_header, print_info, print_success

logger = logging.getLogger(__name__)

# What from_pretrained / a missing optional package can raise while fetching a model.
_FETCH_ERRORS = (ImportError, OSError, ValueError, httpx.HTTPError)


def download_redaction_models():
    """Download content-redaction models (PII + toxicity) for offline use.

    - GLiNER PII model (knowledgator/gliner-pii-base-v1.0, names/addresses), fetched as a
      plain Hugging Face snapshot: the gliner package left the backend in v0.8.0 (RF-R1)
    - Toxicity classifiers: toxic-bert (English) + multilingual-toxic-xlm-roberta

    Since v0.8.0 the detectors run in the engine, which provisions its own model sets
    (engine/models/manifest.toml); this group only keeps the Hugging Face cache warm.

    Skipped unless DOWNLOAD_REDACTION_MODELS=true (default true in the prod image).
    Non-critical: redaction simply runs with fewer detectors if a model is missing.
    """
    print_header('Downloading Content Redaction Models (PII + toxicity)')

    if os.environ.get('DOWNLOAD_REDACTION_MODELS', 'true').lower() != 'true':
        print_info('Skipping redaction models (DOWNLOAD_REDACTION_MODELS != true)')
        return {'redaction': {'status': 'skipped'}}

    models: list[str] = []
    results: dict[str, str | list[str]] = {'status': 'downloaded', 'models': models}

    # GLiNER PII model
    try:
        from huggingface_hub import snapshot_download

        gliner_model = 'knowledgator/gliner-pii-base-v1.0'
        print_info(f'Downloading GLiNER PII model: {gliner_model}')
        snapshot_download(gliner_model)
        print_success(f'  Downloaded: {gliner_model}')
        models.append(gliner_model)
    except _FETCH_ERRORS as e:
        logger.warning('GLiNER PII model download failed', exc_info=True)
        print_error(f'  Failed GLiNER PII model: {e}')
        results['status'] = 'partial'

    # Toxicity models (via transformers AutoModel)
    try:
        from transformers import AutoModelForSequenceClassification, AutoTokenizer

        for tox_model in (
            'unitary/toxic-bert',
            'unitary/multilingual-toxic-xlm-roberta',
        ):
            try:
                print_info(f'Downloading toxicity model: {tox_model}')
                AutoTokenizer.from_pretrained(tox_model)
                AutoModelForSequenceClassification.from_pretrained(tox_model)
                print_success(f'  Downloaded: {tox_model}')
                models.append(tox_model)
            except _FETCH_ERRORS as e:
                logger.warning('toxicity model %s download failed', tox_model, exc_info=True)
                print_error(f'  Failed toxicity model {tox_model}: {e}')
                results['status'] = 'partial'
    except ImportError as e:
        logger.warning('transformers unavailable for toxicity models', exc_info=True)
        print_error(f'  transformers unavailable for toxicity models: {e}')
        results['status'] = 'partial'

    return {'redaction': results}
