import getpass
import json
import logging
import os
import ssl
from pathlib import Path

import certifi
import eth_account
from eth_account.signers.local import LocalAccount

from hyperliquid.exchange import Exchange
from hyperliquid.info import Info

logger = logging.getLogger(__name__)


def setup(base_url=None, skip_ws=False, perp_dexs=None):
    root_dir = Path(__file__).parent.parent.parent
    config_path = os.path.join(root_dir, "config.json")
    with open(config_path) as f:
        config = json.load(f)
    account: LocalAccount = eth_account.Account.from_key(get_secret_key(config))
    address = config["account_address"]
    if address == "":
        address = account.address
    print("Running with account address:", address)
    if address != account.address:
        print("Running with agent address:", account.address)

    # Always initialize Info with skip_ws=True to avoid:
    #  1) SSL cert errors on macOS during __init__
    #  2) Testnet spot metadata IndexError crashes
    info = Info(base_url, skip_ws=True, perp_dexs=perp_dexs)

    user_state = info.user_state(address)
    spot_user_state = info.spot_user_state(address)
    margin_summary = user_state["marginSummary"]
    if float(margin_summary["accountValue"]) == 0 and len(spot_user_state["balances"]) == 0:
        print("Not running the example because the provided account has no equity.")
        url = info.base_url.split(".", 1)[1]
        error_string = f"No accountValue:\nIf you think this is a mistake, make sure that {address} has a balance on {url}.\nIf address shown is your API wallet address, update the config to specify the address of your account, not the address of the API wallet."
        raise Exception(error_string)

    # If WebSocket was requested, start it manually with proper SSL context
    if not skip_ws:
        _start_websocket(info)

    exchange = Exchange(account, base_url, account_address=address, perp_dexs=perp_dexs)
    return address, info, exchange


def _start_websocket(info):
    """
    Manually initialize the WebSocket manager on the Info instance
    with proper SSL certificate handling for macOS, AND auto-reconnect.
    Supports on_reconnect callbacks via info._reconnect_callbacks list.
    """
    from hyperliquid.websocket_manager import WebsocketManager
    import time
    import threading
    import websocket

    ws_manager = WebsocketManager(info.base_url)

    # Allow external code (e.g. GridEngine) to register reconnect callbacks
    info._reconnect_callbacks = []

    # Track originally requested subscriptions so we can resend them on reconnect
    ws_manager._saved_subs = []
    original_subscribe = ws_manager.subscribe

    def persistent_subscribe(subscription, callback, subscription_id=None):
        if subscription not in ws_manager._saved_subs:
            ws_manager._saved_subs.append(subscription)
        return original_subscribe(subscription, callback, subscription_id)

    ws_manager.subscribe = persistent_subscribe

    def persistent_run():
        first_run = True
        while not ws_manager.stop_event.is_set():
            if not first_run:
                logger.warning("WebSocket disconnected. Reconnecting in 5 seconds...")
                time.sleep(5)
                
                # Recreate WebSocketApp
                ws_url = "ws" + info.base_url[len("http") :] + "/ws"
                
                def on_reconnect_open(_ws):
                    logger.info("Persistent WebSocket reconnected!")
                    ws_manager.ws_ready = True
                    # Re-send all saved subscriptions
                    for sub in ws_manager._saved_subs:
                        logger.info(f"Resubscribing to: {sub.get('type')}")
                        ws_manager.ws.send(json.dumps({"method": "subscribe", "subscription": sub}))
                    # Fire reconnect callbacks (e.g. fill reconciliation)
                    for cb in info._reconnect_callbacks:
                        try:
                            cb()
                        except Exception as e:
                            logger.error(f"Reconnect callback error: {e}")
                        
                ws_manager.ws = websocket.WebSocketApp(
                    ws_url, 
                    on_message=ws_manager.on_message, 
                    on_open=on_reconnect_open
                )
                ws_manager.ws_ready = False
                
                # Recreate ping thread since it died when keep_running became False
                ws_manager.ping_sender = threading.Thread(target=ws_manager.send_ping)
                ws_manager.ping_sender.start()
            else:
                first_run = False
                ws_manager.ping_sender.start()

            ssl_context = ssl.create_default_context(cafile=certifi.where())
            ws_manager.ws.run_forever(sslopt={"context": ssl_context})

    ws_manager.run = persistent_run
    ws_manager.daemon = True

    info.ws_manager = ws_manager
    ws_manager.start()
    logger.info("Persistent WebSocket started with auto-reconnect and SSL certificates")


def get_secret_key(config):
    if config["secret_key"]:
        secret_key = config["secret_key"]
    else:
        keystore_path = config["keystore_path"]
        keystore_path = os.path.expanduser(keystore_path)
        if not os.path.isabs(keystore_path):
            root_dir = Path(__file__).parent.parent.parent
            keystore_path = os.path.join(root_dir, keystore_path)
        if not os.path.exists(keystore_path):
            raise FileNotFoundError(f"Keystore file not found: {keystore_path}")
        if not os.path.isfile(keystore_path):
            raise ValueError(f"Keystore path is not a file: {keystore_path}")
        with open(keystore_path) as f:
            keystore = json.load(f)
        password = os.environ.get("KEYSTORE_PASSWORD")
        if not password:
            password = getpass.getpass("Enter keystore password: ")
        secret_key = eth_account.Account.decrypt(keystore, password)
    return secret_key


def setup_multi_sig_wallets():
    config_path = os.path.join(os.path.dirname(__file__), "config.json")
    with open(config_path) as f:
        config = json.load(f)

    authorized_user_wallets = []
    for wallet_config in config["multi_sig"]["authorized_users"]:
        account: LocalAccount = eth_account.Account.from_key(wallet_config["secret_key"])
        address = wallet_config["account_address"]
        if account.address != address:
            raise Exception(f"provided authorized user address {address} does not match private key")
        print("loaded authorized user for multi-sig", address)
        authorized_user_wallets.append(account)
    return authorized_user_wallets