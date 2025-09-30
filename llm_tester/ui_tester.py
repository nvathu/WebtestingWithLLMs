import os.path
import time
import openai
from pathlib import Path
import urllib.parse
import json
import re
from selenium import webdriver
from selenium.webdriver.common.by import By
from selenium.webdriver.support.ui import WebDriverWait
from selenium.webdriver.support import expected_conditions as EC
import random
from bs4 import BeautifulSoup
from datetime import datetime


def filter_html(html_string):
    soup = BeautifulSoup(html_string, "html.parser")

    # Remove all script and style elements
    for script in soup(["script", "style"]):
        script.decompose()

    # Remove the div with id 'coverage'
    coverage_div = soup.find(id="coverage")
    if coverage_div:
        coverage_div.decompose()

    # Convert HTML object back to a string without additional newlines
    return str(soup)


def format_past_actions(past_actions):
    if not past_actions:
        return "No actions available. "

    formatted_actions = "\n"
    for action in past_actions:
        formatted_actions += f"Step {action['step']}: Action: {action['action']} | Observation: {action['observation']} | Coverage Percentage: {action['coverage percentage']}%\n"
    return formatted_actions


def custom_logger(msg, log_messages):
    print(msg)
    log_messages.append(f"{datetime.now()}:{msg}")
    return log_messages


def run_ui_test(url, delay, interactions, load_wait_time, test_type, output_dir, focus_button=None):
    # Convert URL if it's a local path
    if os.path.isfile(url):
        url = Path(url).as_uri()
    elif not urllib.parse.urlsplit(url).scheme:
        url = Path(os.path.abspath(url)).as_uri()

    log_messages = []

    config = {
        "url": url,
        "delay": delay,
        "interactions": interactions,
        "load_wait_time": load_wait_time,
        "test_type": test_type,
        "output_dir": output_dir,
    }

    log_messages = custom_logger(f"Configuration: {json.dumps(config, indent=2)}", log_messages)
    log_messages = custom_logger(f"Starting the test on URL: {url}", log_messages)

    # Load OpenAI API key
    with open("openai_key.json", "r") as file:
        openai.api_key = json.load(file)["key"]

    # Open browser
    browser = webdriver.Chrome()
    browser.get(url)

    WebDriverWait(browser, load_wait_time).until(EC.presence_of_element_located((By.TAG_NAME, "body")))
    log_messages = custom_logger("Web page loaded successfully.", log_messages)

    filtered_html = filter_html(browser.page_source)
    past_actions = []

    for i in range(interactions):
        buttons = browser.find_elements(By.XPATH, "//button")
        display_element = browser.find_element(By.ID, "display")
        element = None

        # Focus button list
        focus_buttons = focus_button if focus_button else []

        if test_type == "monkey":
            weighted_buttons = []
            for button in buttons:
                text_val = button.text.strip()
                if text_val in focus_buttons:
                    weighted_buttons.extend([button] * 5)  # higher chance
                else:
                    weighted_buttons.append(button)
            element = random.choice(weighted_buttons)

        elif test_type in ["gpt-4", "gpt-3.5-turbo"]:
            clickable_elements_data = []
            for button in buttons:
                btn_id = button.get_attribute("id")
                if btn_id:
                    clickable_elements_data.append(btn_id)
                else:
                    onclick_val = button.get_attribute("onclick")
                    text_val = button.text.strip()
                    clickable_elements_data.append(f"onclick:{onclick_val}|text:{text_val}")

            focus_instruction = f"Special testing focus: Prioritize testing {focus_buttons}. " if focus_buttons else ""

            prompt = (
                f"Given a web application, you are tasked with testing its functionality. "
                f"{focus_instruction}"
                f"Here is the filtered HTML source code: '{filtered_html}'. "
                f"Allowed click IDs: {clickable_elements_data}. "
                f"Past actions: {format_past_actions(past_actions)} "
                f"Please output the id of the element to click next and provide a brief explanation."
            )

            functions = [
                {
                    "name": "select_element",
                    "description": "Selects an element given its ID and provide explanation",
                    "parameters": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string"},
                            "explanation": {"type": "string"},
                        },
                        "required": ["id", "explanation"],
                    },
                }
            ]

            response = openai.ChatCompletion.create(
                model=test_type,
                messages=[{"role": "user", "content": prompt}],
                functions=functions,
                function_call={"name": "select_element"},
            )

            response_message = response["choices"][0]["message"]

            if response_message.get("function_call"):
                function_args = json.loads(response_message["function_call"]["arguments"])
                action_id = function_args.get("id")
                log_messages = custom_logger(function_args.get("explanation"), log_messages)

                # Weighted  focus buttons > GPT recommendation > others
                weighted_buttons = []
                for button in buttons:
                    btn_id = button.get_attribute("id")
                    onclick_val = button.get_attribute("onclick")
                    text_val = button.text.strip()

                    is_gpt_choice = (btn_id and action_id == f"id:{btn_id}") or (action_id == f"onclick:{onclick_val}|text:{text_val}")

                    if text_val in focus_buttons:
                        weighted_buttons.extend([button] * 5)
                    elif is_gpt_choice:
                        weighted_buttons.extend([button] * 3)
                    else:
                        weighted_buttons.append(button)

                element = random.choice(weighted_buttons)
                if not element:
                    raise Exception(f"No button found matching: {action_id}")
            else:
                raise Exception(f"GPT did not make a function call: {response_message}")

        else:
            raise ValueError(f"Invalid test type: {test_type}")

        element.click()

        # Handle alert
        try:
            alert = browser.switch_to.alert
            log_messages = custom_logger(f"Alert found: {alert.text}. Accepting.", log_messages)
            alert.accept()
        except:
            pass

        # Coverage
        try:
            coverage_element = browser.find_element(By.ID, "percentage")
            coverage_text = coverage_element.text
            coverage_percentage = re.search(r"(\d+.\d+)%", coverage_text).group(1)
        except:
            coverage_percentage = None

        current_observation = display_element.get_attribute("value")
        current_action = element.get_attribute("id")

        log_messages = custom_logger(
            f"Action {i+1}: {test_type.capitalize()} tester clicked '{current_action}' | Observation: {current_observation} | Coverage: {coverage_percentage}%",
            log_messages
        )

        past_actions.append({
            "step": (i + 1),
            "action": current_action,
            "observation": current_observation,
            "coverage percentage": coverage_percentage,
        })

        time.sleep(delay)

    # Extract coverage
    coverage_json_string = browser.execute_script("return JSON.stringify(coverage)")
    coverage_data = json.loads(coverage_json_string)
    covered_blocks = total_blocks = 0
    for key, value in coverage_data.items():
        if isinstance(value, dict):
            for block, times in value.items():
                total_blocks += 1
                if times > 0:
                    covered_blocks += 1
        elif isinstance(value, int):
            total_blocks += 1
            if value > 0:
                covered_blocks += 1

    coverage_percentage = round((covered_blocks / total_blocks) * 100, 2) if total_blocks > 0 else 0
    log_messages = custom_logger(f"Final coverage: {coverage_percentage}%", log_messages)

    browser.quit()

    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    output_dir = os.path.join(output_dir, timestamp)
    os.makedirs(output_dir, exist_ok=True)

    with open(os.path.join(output_dir, "config.json"), "w") as file:
        json.dump(config, file, indent=4)
    with open(os.path.join(output_dir, "past_actions.json"), "w") as file:
        json.dump(past_actions, file, indent=4)
    with open(os.path.join(output_dir, "output.log"), "w") as log_file:
        for message in log_messages:
            log_file.write(f"{message}\n")

    return log_messages, past_actions
