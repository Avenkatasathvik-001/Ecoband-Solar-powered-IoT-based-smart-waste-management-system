import time
import requests
import multiprocessing

THINGSPEAK_URL = (
    "https://api.thingspeak.com/channels/3627690/feeds.json"
    "?api_key=81R0LJR1NMU9ZWTR&results=2"
)

CALORIFIC_VALUE = 8  # MJ/kg


def compute_energy(weight_grams):
    """Same logic as calorify.py"""
    weight_kg = weight_grams / 1000.0
    thermal_energy = weight_kg * CALORIFIC_VALUE  # MJ
    total_energy = thermal_energy / 3.6           # kWh
    electricity = total_energy * 0.20
    useful_heat = total_energy * 0.60
    return {
        "weight_grams": weight_grams,
        "weight_kg": round(weight_kg, 4),
        "thermal_mj": round(thermal_energy, 4),
        "total_kwh": round(total_energy, 5),
        "electricity_kwh": round(electricity, 5),
        "useful_heat_kwh": round(useful_heat, 5),
    }


def run_calorify(energy_queue, stop_event, manual_queue):
    """
    Reads Thingspeak every 15 seconds.
    - If manual_queue has a value, uses it instead (manual override).
    - Skips if the value is the same as the previous reading (no duplicate).
    - Pushes computed dict to energy_queue.
    """
    last_value = None
    last_manual = None

    while not stop_event.is_set():
        try:
            # Check manual override first
            manual = None
            try:
                # short wait: a value queued just before Start may still be in transit
                manual = manual_queue.get(timeout=0.5)
            except Exception:
                pass

            if manual is not None:
                weight = float(manual)
                source = "manual"
                last_manual = weight
            else:
                if last_manual is not None:
                    # Manual still active until new reading? Use last manual.
                    weight = last_manual
                    source = "manual"
                else:
                    resp = requests.get(THINGSPEAK_URL, timeout=10)
                    data = resp.json()
                    weight = float(data["feeds"][-1]["field2"])
                    source = "thingspeak"

            # Duplicate check
            if weight != last_value:
                last_value = weight
                result = compute_energy(weight)
                result["source"] = source
                result["timestamp"] = time.time()
                energy_queue.put(result)
                print(f"[CALORIFY] {source} -> {weight}g -> "
                      f"{result['total_kwh']} kWh")

        except Exception as e:
            print(f"[CALORIFY] Error: {e}")

        # Wait 15s, but check stop_event periodically
        for _ in range(15):
            if stop_event.is_set():
                break
            time.sleep(1)

    print("[CALORIFY] Stopped.")