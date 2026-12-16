"""Write a local-only discovery inventory; never migrates or writes the DB."""
import argparse
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.flowinone.catalog.home_inventory import inventory, readonly_database
from src.flowinone.resource_library.settings import get_resource_settings


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', type=Path, default=get_resource_settings().database_path)
    parser.add_argument('--mode', choices=('nsfw', 'general', 'music'), default='nsfw')
    parser.add_argument('--source', action='append', choices=('eagle', 'local', 'bookmarks', 'resources'))
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    with readonly_database(args.database) as database:
        report = inventory(database, mode=args.mode, sources=tuple(args.source or ['eagle']))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(json.dumps({key: value for key, value in report.items()
                      if key not in {'tags', 'album_samples'}}, ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
