"""
scripts/test_run.py
Quick start script to test data ingestion and propagation.
"""
from src.ingest import download_tle_catalog, parse_tle_file
from src.propagate import create_satellite_object
from src.utils import get_timescale
import numpy as np

def main():
    # 1. Download and parse TLEs
    tle_path = download_tle_catalog()
    satellites = parse_tle_file(tle_path)
    
    if not satellites:
        print("Failed to load satellites.")
        return

    ts = get_timescale()
    
    # Pick the first two satellites from the catalog for testing
    name1, l1_1, l2_1 = satellites[0]
    name2, l1_2, l2_2 = satellites[1]
    
    sat1 = create_satellite_object(name1, l1_1, l2_1, ts)
    sat2 = create_satellite_object(name2, l1_2, l2_2, ts)
    
    print(f"Loaded test pair: {name1} vs {name2}")
    
    # 2. Propagate over the next 2 hours (1-minute steps)
    t0 = ts.now()
    t_end = ts.tt + (2.0 / 24.0) 
    times = ts.linspace(t0, t_end, 120)
    
    pos1 = sat1.at(times).position.km
    pos2 = sat2.at(times).position.km
    
    # 3. Calculate distance
    distances = np.linalg.norm(pos1 - pos2, axis=0)
    min_dist = np.min(distances)
    
    print(f"Minimum miss distance over the next 2 hours: {min_dist:.2f} km")

if __name__ == "__main__":
    main()