import argparse
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser(
        description='Clean local music tags and organize tracks into artist/album folders.',
    )
    parser.add_argument('library', type=Path, help='music library to scan recursively')
    parser.add_argument('output', type=Path, help='separate folder for the organized library')
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument('--apply', action='store_true', help='write cleaned copies')
    mode.add_argument('--move', action='store_true', help='remove each original after its organized copy is verified')
    args = parser.parse_args()
    library, output = args.library.resolve(), args.output.resolve()
    if not library.is_dir():
        parser.error(f'Library is not a directory: {library}')
    if library.is_relative_to(output) or output.is_relative_to(library):
        parser.error('Library and output must be separate, non-nested folders.')
    if output.exists() and not output.is_dir():
        parser.error(f'Output is not a directory: {output}')

    try:
        import mutagen
    except ModuleNotFoundError:
        parser.exit(2, 'Install Mutagen with python -m pip install -r requirements.txt\n')
    if __package__:
        from .core import apply_item, build_plan, scan
    else:
        from core import apply_item, build_plan, scan

    try:
        tracks, errors = scan(library)
        items = build_plan(library, output, tracks)
        failed = len(errors)
        completed = 0
        for error in errors:
            print(f'Skipped {error}', file=sys.stderr)
        for item in items:
            source = item.track.source.relative_to(library)
            destination = item.destination.relative_to(output)
            try:
                if item.error:
                    raise ValueError(item.error)
                if args.apply or args.move:
                    status = apply_item(item, output, move=args.move)
                else:
                    status = 'Preview'
                print(f'{status}  {source} -> {destination}')
                for note in item.notes:
                    print(f'  {note}')
                completed += 1
            except (OSError, ValueError, mutagen.MutagenError) as exc:
                print(f'Skipped {source} -> {destination}: {exc}', file=sys.stderr)
                failed += 1
        if not items and not errors:
            print('No supported audio files found.')
        else:
            label = 'Organized' if args.apply or args.move else 'Planned'
            print(f'{label} {completed} track(s). Skipped {failed}.')
        return int(bool(failed))
    except KeyboardInterrupt:
        print('Interrupted.', file=sys.stderr)
        return 130


if __name__ == '__main__':
    sys.exit(main())
