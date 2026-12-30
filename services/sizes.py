"""A file size in words, the same figure everywhere a sentence names one."""


def size_words(size: int) -> str:
    """"1.6 GB", "820 MB": counted in 1024s, as the screens count."""
    value = float(size or 0)
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if value < 1024 or unit == 'TB':
            return f"{value:.1f} {unit}" if unit in ('GB', 'TB') else f"{value:.0f} {unit}"
        value /= 1024
    return f"{size} B"
