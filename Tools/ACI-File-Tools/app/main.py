from argparse import ArgumentParser

from nicegui import app, ui

from app.main_window import index


def main() -> None:
    parser = ArgumentParser(description='ACI File Tools')
    parser.add_argument('--browser', action='store_true', help='Open the tool in a local browser')
    parser.add_argument('--port', type=int, help='Use this port in browser mode')
    parser.add_argument('--no-open', action='store_true', help='Start browser mode without opening a browser tab')
    args = parser.parse_args()
    if (args.port is not None or args.no_open) and not args.browser:
        parser.error('--port and --no-open require --browser')

    app.native.window_args['min_size'] = (780, 600)
    ui.run(
        index, title='ACI File Tools', favicon='🗂️', host='127.0.0.1', port=args.port,
        native=not args.browser, window_size=None if args.browser else (1440, 920),
        show=not args.no_open, dark=True, reload=False, access_log=False,
        binding_refresh_interval=None, show_welcome_message=False,
    )


if __name__ == '__main__':
    main()
