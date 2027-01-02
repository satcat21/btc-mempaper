"""The address tables of the config: wallets, miners and block rewards."""


def labelled_addresses(table):
    """{address: comment} of a settings table."""
    return {entry['address'].strip(): (entry.get('comment') or '').strip()
            for entry in table or []
            if isinstance(entry, dict) and (entry.get('address') or '').strip()}
