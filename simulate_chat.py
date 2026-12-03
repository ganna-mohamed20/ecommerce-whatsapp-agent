"""
Terminal chat simulator: test the agent and all tools without a phone.

Run:  python simulate_chat.py               (interactive)
      python simulate_chat.py --demo        (runs the scripted multi-tool scenario)
      python simulate_chat.py --phone 201112223334

Commands inside the chat:
  /phone <number>  switch to another customer (shows session isolation)
  /reset           forget this customer's chat history
  /cart            print the real cart straight from the backend
  /tools           toggle printing the tool calls of each turn (on by default)
  /quit            exit
"""

import argparse
import json
import logging

import agent
import tools

DEMO_SCRIPT = [
    "مساء الخير، شوفلي الكيبورد الميكانيكال والماوس الجيمينج متاحين ولا لأ؟ "
    "وضيفلي واحد من كل نوع للسلة، واعملي تشيك أوت لعنواني في القاهرة - المعادي.",
    "Is the Bluetooth speaker in stock? If yes add 1 to my cart.",
    "What's the status of my last order?",
    "Cancel that order please.",
]

CYAN, YELLOW, GREEN, DIM, RESET = "\033[96m", "\033[93m", "\033[92m", "\033[2m", "\033[0m"


def backend_ok() -> bool:
    result = tools.list_categories()
    if not result["success"]:
        print(f"{YELLOW}Backend not reachable at {tools.BACKEND_URL}: {result['error']}{RESET}")
        print("Start it first:  cd backend && python seed_data.py && uvicorn main:app --reload")
        return False
    return True


def run_turn(phone: str, text: str, show_tools: bool) -> None:
    reply, calls = agent.handle_message(phone, text, return_tool_calls=True)
    if show_tools:
        for i, call in enumerate(calls, 1):
            print(f"{DIM}  [tool {i}] {call}{RESET}")
    print(f"{GREEN}Agent:{RESET} {reply}\n")


def main() -> None:
    parser = argparse.ArgumentParser(description="Chat with the store agent in the terminal.")
    parser.add_argument("--phone", default="201000000001", help="Customer phone number / session id")
    parser.add_argument("--demo", action="store_true", help="Run the scripted multi-tool demo")
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING)
    if not backend_ok():
        return
    agent.get_client()

    phone, show_tools = args.phone, True
    print(f"{CYAN}WhatsApp agent simulator - customer {phone}. Type /quit to exit.{RESET}\n")

    if args.demo:
        for text in DEMO_SCRIPT:
            print(f"{YELLOW}You ({phone}):{RESET} {text}")
            run_turn(phone, text, show_tools)
        return

    while True:
        try:
            text = input(f"{YELLOW}You ({phone}):{RESET} ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not text:
            continue
        if text == "/quit":
            break
        if text.startswith("/phone"):
            parts = text.split(maxsplit=1)
            if len(parts) == 2:
                phone = parts[1].strip()
                print(f"{CYAN}Switched to customer {phone}{RESET}\n")
            continue
        if text == "/reset":
            agent.reset_session(phone)
            print(f"{CYAN}Session reset for {phone}{RESET}\n")
            continue
        if text == "/cart":
            print(json.dumps(tools.get_customer_cart(phone), indent=2, ensure_ascii=False), "\n")
            continue
        if text == "/tools":
            show_tools = not show_tools
            print(f"{CYAN}Tool trace {'on' if show_tools else 'off'}{RESET}\n")
            continue
        run_turn(phone, text, show_tools)


if __name__ == "__main__":
    main()
