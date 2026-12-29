"""python3 -m forge.web --simulate, or --store FILE for the store of a running engine."""
import argparse

from .server import Live, Server


def main():
    parser = argparse.ArgumentParser(prog='python3 -m forge.web', description='The screens of Forge, for this computer only.')
    what = parser.add_mutually_exclusive_group(required=True)
    what.add_argument('--simulate', action='store_true', help='an invented shop, with simulated agents')
    what.add_argument('--store', metavar='FILE', help='the store of a running engine')
    parser.add_argument('--port', type=int, default=8790)
    parser.add_argument('--seed', type=int, default=7, help='another invented day')
    args = parser.parse_args()
    if args.simulate:
        from .simulate import Simulation
        host = Simulation(args.seed)
    else:
        host = Live(args.store)
    server = Server(host, args.port)
    host.start()
    print(f'Forge{" (simulation)" if args.simulate else ""}: http://127.0.0.1:{server.server_port}', flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        host.stop()
        server.server_close()


if __name__ == '__main__':
    main()
