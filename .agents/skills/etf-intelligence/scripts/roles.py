"""Role-specific views of one frozen packet, suitable for separate Codex contexts."""
def role_packets(run, symbol, history=()):
    item = run["analysis"][symbol]
    events = run["events"]
    mapped = item["mapped"]
    shared = {"symbol":symbol,"as_of":run["as_of"],"mode":run["mode"],"evidence_digest":run["evidence_digest"],
              "citations":run["citations"],"fund":item["fund"],"scenario":item["scenario"]}
    material = {"technicals":item["technicals"],"metrics":item["metrics"],"mapped":mapped,
                "market":run["market"],"regime":run["regime"],"score":item["rating"]}
    # The two debate prompts contain identical observations and neither contains another role's opinion.
    return {"common":shared,"roles":{
        "technical_analyst":{"technicals":item["technicals"],"metrics":item["metrics"]},
        "macroeconomic_analyst":{"regime":run["regime"],"releases":[e for e in events if e["kind"]=="macro"]},
        "political_regulatory_analyst":[e for e in mapped if e["kind"] in {"political","regulatory","legislation","geopolitical","congressional"}],
        "corporate_sec_analyst":[e for e in events if e["kind"]=="corporate"],
        "news_sentiment_analyst":[e for e in events if e["kind"] in {"news","sentiment","social","reddit","commentary","catalyst"}],
        "etf_exposure_analyst":mapped,"bullish_researcher":material,"bearish_researcher":material,
        "risk_manager":{"scenario":item["scenario"],"risk_gate":item["veto"],"market_risk":run["market_risk"]},
        "quantitative_validation_researcher":{"weights":run["strategy"]["factor_weights"],"score":item["rating"],
                                               "validation":"use archived validation reports and paired replay"},
        "trade_historian":list(history),"strategy_learning_researcher":{"eligible_evidence":"mature analytical trajectories and weekly postmortems"}}}
