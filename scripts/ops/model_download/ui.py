"""Console output helpers of the NLTK downloader."""


def print_header(text: str) -> None:
    """Print formatted header."""
    print(f'\n{"=" * 60}')
    print(f'  {text}')
    print(f'{"=" * 60}\n')


def print_info(text: str) -> None:
    """Print info message."""
    print(f'ℹ️  {text}')


def print_success(text: str) -> None:
    """Print success message."""
    print(f'✅ {text}')


def print_error(text: str) -> None:
    """Print error message."""
    print(f'❌ {text}')
