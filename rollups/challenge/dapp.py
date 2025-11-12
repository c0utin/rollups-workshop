from os import environ
import logging
import requests
from eth_abi import encode
import json

logging.basicConfig(level="INFO")
logger = logging.getLogger(__name__)

rollup_server = environ["ROLLUP_HTTP_SERVER_URL"]
logger.info(f"HTTP rollup_server url is {rollup_server}")

# Portal addresses
ERC20_PORTAL_ADDRESS = "0xc700D6aDd016eECd59d989C028214Eaa0fCC0051".lower()
INPUT_BOX_ADDRESS = "0xc70074BDD26d8cF983Ca6A5b89b8db52D5850051".lower()

# print(Web3.keccak(b"transfer(address,uint256)"))
ERC20_TRANSFER_FUNCTION_SELECTOR = b'\xa9\x05\x9c\xbb*\xb0\x9e\xb2\x19X?JY\xa5\xd0b:\xde4m\x96+\xcdNF\xb1\x1d\xa0G\xc9\x04\x9b'[:4]

# Crowdfunding state
campaign_owner = None
campaign_target = 0
campaign_raised = 0
campaign_active = False
investors = {}
token_address_to_be_used = None


def str2hex(string):
    """
    Encode a string as an hex string
    """
    return binary2hex(str2binary(string))


def str2binary(string):
    """
    Encode a string as an binary string
    """
    return string.encode("utf-8")


def binary2hex(binary):
    """
    Encode a binary as an hex string
    """
    return "0x" + binary.hex()


def hex2binary(hexstr):
    """
    Decodes a hex string into a regular byte string
    """
    return bytes.fromhex(hexstr[2:])


def hex2str(hexstr):
    """
    Decodes a hex string into a regular string
    """
    return hex2binary(hexstr).decode("utf-8")


def send_voucher(voucher):
    send_post("voucher", voucher)


def send_notice(notice):
    send_post("notice", notice)


def send_report(report):
    send_post("report", report)


def send_exception(exception):
    send_post("exception", exception)


def send_post(endpoint, json_data):
    response = requests.post(rollup_server + f"/{endpoint}", json=json_data)
    logger.info(
        f"/{endpoint}: Received response status {response.status_code} body {response.content}")


def handle_erc20_deposit(payload):
    global campaign_active, campaign_raised, campaign_target, campaign_owner, investors, token_address_to_be_used
    """
    Process ERC20 deposit from portal and create voucher to return tokens
    Payload format from ERC20Portal:
    - bytes 0-1: success (bool)
    - bytes 1-21: token address
    - bytes 21-41: depositor address
    - bytes 41-73: amount (uint256)
    - bytes 73+: extra data
    """
    binary = hex2binary(payload)

    # Parse deposit data
    token_address = binary2hex(binary[1:21])
    depositor_bytes = binary[21:41]
    depositor = binary2hex(depositor_bytes)
    amount = int.from_bytes(binary[41:73], "big")
    deposit_data = binary[73:]

    logger.info(f"ERC20 Deposit received:")
    logger.info(f"Token: {token_address}")
    logger.info(f"Depositor: {depositor}")
    logger.info(f"Amount: {amount}")
    logger.info(f"Deposit data: {deposit_data}")

    if not campaign_active:
        logger.info("No active campaign, returning funds.")
        # Create voucher to transfer tokens back to depositor
        data = encode(['address', 'uint256'], [depositor_bytes, amount])
        voucher_payload = binary2hex(ERC20_TRANSFER_FUNCTION_SELECTOR + data)
        voucher = {
            "destination": token_address,
            "value": "0x0000000000000000000000000000000000000000000000000000000000000000",
            "payload": voucher_payload
        }
        send_voucher(voucher)
        send_report({"payload": str2hex("No active campaign, funds returned.")})
        return

    if token_address_to_be_used is None:
        token_address_to_be_used = token_address
    elif token_address != token_address_to_be_used:
        logger.warning(f"Invalid token. Campaign accepts {token_address_to_be_used}, but received {token_address}.")
        # Return funds
        data = encode(['address', 'uint256'], [depositor_bytes, amount])
        voucher_payload = binary2hex(ERC20_TRANSFER_FUNCTION_SELECTOR + data)
        voucher = {
            "destination": token_address,
            "value": "0x0000000000000000000000000000000000000000000000000000000000000000",
            "payload": voucher_payload
        }
        send_voucher(voucher)
        send_report({"payload": str2hex(f"Invalid token, funds returned. Campaign accepts {token_address_to_be_used}")})
        return

    campaign_raised += amount
    investors[depositor] = investors.get(depositor, 0) + amount

    notice_payload = str2hex(f"Investor {depositor} invested {amount} tokens. Total raised: {campaign_raised}/{campaign_target}")
    send_notice({"payload": notice_payload})

    if campaign_raised >= campaign_target:
        logger.info(f"Campaign target reached! Transferring {campaign_raised} tokens to owner {campaign_owner}")

        # Create voucher to transfer funds to owner
        owner_address_bytes = hex2binary(campaign_owner)
        data = encode(['address', 'uint256'], [owner_address_bytes, campaign_raised])
        voucher_payload = binary2hex(ERC20_TRANSFER_FUNCTION_SELECTOR + data)
        voucher = {
            "destination": token_address_to_be_used,
            "value": "0x0000000000000000000000000000000000000000000000000000000000000000",
            "payload": voucher_payload
        }
        send_voucher(voucher)

        notice_payload = str2hex(f"Campaign successful! {campaign_raised} tokens transferred to owner {campaign_owner}.")
        send_notice({"payload": notice_payload})

        # Reset campaign
        campaign_active = False
        campaign_raised = 0
        campaign_target = 0
        campaign_owner = None
        investors = {}
        token_address_to_be_used = None


def handle_advance(data):
    logger.info(f"Received advance request data")

    status = "accept"
    sender = data["metadata"]["msg_sender"].lower()
    payload = data["payload"]

    try:
        # Check if input came from ERC20 Portal
        if sender == ERC20_PORTAL_ADDRESS:
            logger.info("Input from ERC20 Portal - processing deposit")
            handle_erc20_deposit(payload)

        # Check if input came from InputBox (regular user input)
        else:
            logger.info(f"Input from {sender} - processing as regular input")
            try:
                # Try to decode as string
                payload_str = hex2str(payload)
                logger.info(f"Received string input: {payload_str}")

                if payload_str.startswith("create_campaign:"):
                    global campaign_active, campaign_target, campaign_owner, campaign_raised, investors, token_address_to_be_used
                    if campaign_active:
                        send_report({"payload": str2hex("A campaign is already active.")})
                        return "reject"

                    parts = payload_str.split(":")
                    if len(parts) == 2 and parts[1].isdigit():
                        target = int(parts[1])
                        campaign_owner = sender
                        campaign_target = target
                        campaign_raised = 0
                        campaign_active = True
                        investors = {}
                        token_address_to_be_used = None

                        notice_payload = str2hex(f"Campaign created by {campaign_owner} with target {campaign_target}")
                        send_notice({"payload": notice_payload})
                    else:
                        send_report({"payload": str2hex("Invalid create_campaign format. Use 'create_campaign:<target_amount>'.")})
                else:
                    notice_payload = str2hex(f"Received input: {payload_str}")
                    send_notice({"payload": notice_payload})

            except Exception as e:
                logger.info(f"Could not decode payload as string: {e}")
                send_report(
                    {"payload": str2hex(f"Unknown input format from {sender}")})

    except Exception as e:
        status = "reject"
        msg = f"Error processing input: {e}"
        logger.error(msg)
        send_report({"payload": str2hex(msg)})

    return status


def handle_inspect(data):
    logger.info(f"Received inspect request data {data}")
    
    status = {
        "campaign_active": campaign_active,
        "campaign_owner": campaign_owner,
        "campaign_target": campaign_target,
        "campaign_raised": campaign_raised,
        "token_address": token_address_to_be_used,
        "investors": investors
    }
    
    report_payload = str2hex(json.dumps(status))
    send_report({"payload": report_payload})
    return "accept"


handlers = {
    "advance_state": handle_advance,
    "inspect_state": handle_inspect,
}

finish = {"status": "accept"}

while True:
    logger.info("Sending finish")
    response = requests.post(rollup_server + "/finish", json=finish)
    logger.info(f"Received finish status {response.status_code}")
    if response.status_code == 202:
        logger.info("No pending rollup request, trying again")
    else:
        rollup_request = response.json()
        handler = handlers[rollup_request["request_type"]]
        finish["status"] = handler(rollup_request["data"])