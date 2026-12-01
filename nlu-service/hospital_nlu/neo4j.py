from __future__ import annotations

import os
import time
from typing import Any, Dict, List, Optional


class Neo4jManager:
    def __init__(self, uri: Optional[str] = None, user: Optional[str] = None,
                 password: Optional[str] = None, enabled: bool = True):
        self.uri = uri or os.getenv("NEO4J_URI", "bolt://127.0.0.1:7687")
        self.user = user or os.getenv("NEO4J_USER", "neo4j")
        self.password = password or os.getenv("NEO4J_PASSWORD", "")
        self.enabled = enabled
        self._driver = None
        self._available = True
        self._failure_cooldown_sec = 30
        self._last_failure_ts = 0.0

    def _is_available(self) -> bool:
        if not self.enabled:
            return False
        if not self._available:
            if time.monotonic() - self._last_failure_ts > self._failure_cooldown_sec:
                self._available = True
            else:
                return False
        return True

    def _mark_unavailable(self) -> None:
        self._available = False
        self._last_failure_ts = time.monotonic()

    def get_driver(self):
        if not self._is_available():
            return None
        if self._driver is None:
            try:
                from neo4j import GraphDatabase
                self._driver = GraphDatabase.driver(
                    self.uri,
                    auth=(self.user, self.password),
                    connection_acquisition_timeout=1,
                    connection_timeout=1,
                )
            except Exception:
                self._mark_unavailable()
                return None
        return self._driver

    def query_graph(self, symptom_name: str, population_name: Optional[str] = None) -> List[Dict[str, Any]]:
        driver = self.get_driver()
        if driver is None:
            return []
        try:
            with driver.session() as session:
                if population_name:
                    cypher = (
                        "MATCH (s:Symptom)-[r:BELONGS_TO]->(d:Department) "
                        "WHERE s.name = $symptom OR $symptom IN s.aliases "
                        "OPTIONAL MATCH (s)-[p:AFFECTS]->(pop:Population {name: $population}) "
                        "RETURN d.name AS department, r.weight AS baseScore, "
                        "CASE WHEN p IS NOT NULL AND p.preferredDepartment = d.name "
                        "     THEN p.relevance ELSE 0.0 END AS popBoost, "
                        "(r.weight + CASE WHEN p IS NOT NULL AND p.preferredDepartment = d.name "
                        "     THEN p.relevance ELSE 0.0 END) AS totalScore "
                        "ORDER BY totalScore DESC LIMIT 5"
                    )
                    result = session.run(cypher, symptom=symptom_name, population=population_name)
                else:
                    cypher = (
                        "MATCH (s:Symptom)-[r:BELONGS_TO]->(d:Department) "
                        "WHERE s.name = $symptom OR $symptom IN s.aliases "
                        "RETURN d.name AS department, r.weight AS baseScore, "
                        "0.0 AS popBoost, r.weight AS totalScore "
                        "ORDER BY totalScore DESC LIMIT 5"
                    )
                    result = session.run(cypher, symptom=symptom_name)
                departments = []
                for record in result:
                    departments.append({
                        "department": record["department"],
                        "baseScore": record["baseScore"],
                        "popBoost": record.get("popBoost", 0.0),
                        "totalScore": record["totalScore"],
                    })
                return departments
        except Exception:
            self._mark_unavailable()
            return []

    def query_disease_by_symptom(self, symptom_name: str, limit: int = 3) -> List[Dict[str, Any]]:
        """Query diseases linked to a symptom with their descriptions and causes."""
        driver = self.get_driver()
        if driver is None:
            return []
        try:
            with driver.session() as session:
                cypher = (
                    "MATCH (s:Symptom)-[:HAS_DISEASE]->(d:Disease) "
                    "WHERE s.name = $symptom OR $symptom IN s.aliases "
                    "RETURN d.name AS name, d.desc AS description, d.cause AS cause "
                    "LIMIT $limit"
                )
                result = session.run(cypher, symptom=symptom_name, limit=limit)
                diseases = []
                for record in result:
                    diseases.append({
                        "name": record["name"],
                        "description": record["description"] or "",
                        "cause": record["cause"] or "",
                    })
                return diseases
        except Exception:
            self._mark_unavailable()
            return []

    def query_disease_full(self, disease_name: str) -> Optional[Dict[str, Any]]:
        """Return all attributes of a disease by name."""
        driver = self.get_driver()
        if driver is None:
            return None
        try:
            with driver.session() as session:
                cypher = (
                    "MATCH (d:Disease {name: $name}) "
                    "RETURN d.name AS name, d.desc AS desc, d.cause AS cause, "
                    "d.drugs AS drugs, d.cure_way AS cure_way, d.prevent AS prevent, "
                    "d.do_eat AS do_eat, d.not_eat AS not_eat, d.check AS check"
                )
                result = session.run(cypher, name=disease_name)
                record = result.single()
                if record is None:
                    return None
                return {
                    "name": record["name"],
                    "desc": record["desc"] or "",
                    "cause": record["cause"] or "",
                    "drugs": record["drugs"] or "",
                    "cure_way": record["cure_way"] or "",
                    "prevent": record["prevent"] or "",
                    "do_eat": record["do_eat"] or "",
                    "not_eat": record["not_eat"] or "",
                    "check": record["check"] or "",
                }
        except Exception:
            self._mark_unavailable()
            return None
