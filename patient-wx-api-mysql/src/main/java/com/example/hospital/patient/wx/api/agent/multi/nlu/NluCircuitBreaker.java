package com.example.hospital.patient.wx.api.agent.multi.nlu;

import org.slf4j.Logger;
import org.slf4j.LoggerFactory;

import java.util.concurrent.atomic.AtomicInteger;

/**
 * Simple circuit breaker for NLU HTTP calls.
 *
 * Three states: CLOSED (normal), OPEN (fail fast), HALF_OPEN (probe).
 * Transitions: CLOSED → OPEN after N consecutive failures.
 *              OPEN → HALF_OPEN after cooldown expires.
 *              HALF_OPEN → CLOSED on success, → OPEN on failure.
 *
 * Thread-safe via volatile state + AtomicInteger failure counter.
 */
public class NluCircuitBreaker {
    private static final Logger log = LoggerFactory.getLogger(NluCircuitBreaker.class);

    private enum State { CLOSED, OPEN, HALF_OPEN }

    private volatile State state = State.CLOSED;
    private final int failureThreshold;
    private final long cooldownMillis;
    private final AtomicInteger consecutiveFailures = new AtomicInteger(0);
    private volatile long openedAt;
    private volatile long lastStateChangeAt = System.currentTimeMillis();

    public NluCircuitBreaker(int failureThreshold, long cooldownMillis) {
        this.failureThreshold = Math.max(1, failureThreshold);
        this.cooldownMillis = Math.max(1000, cooldownMillis);
    }

    /**
     * Called before each request. Returns true if the request should proceed.
     * When OPEN and cooldown has elapsed, transitions to HALF_OPEN and allows one probe.
     */
    public boolean allowRequest() {
        State current = state;
        if (current == State.CLOSED) {
            return true;
        }
        if (current == State.OPEN) {
            long elapsed = System.currentTimeMillis() - openedAt;
            if (elapsed >= cooldownMillis) {
                state = State.HALF_OPEN;
                log.info("NLU circuit breaker: OPEN → HALF_OPEN (cooldown {}ms elapsed)", elapsed);
                return true;
            }
            log.debug("NLU circuit breaker: request blocked (OPEN, {}ms remaining)",
                    cooldownMillis - elapsed);
            return false;
        }
        // HALF_OPEN: allow a single probe
        return true;
    }

    /**
     * Called after a successful request. Resets the breaker to CLOSED.
     */
    public void recordSuccess() {
        State prev = state;
        consecutiveFailures.set(0);
        state = State.CLOSED;
        if (prev != State.CLOSED) {
            lastStateChangeAt = System.currentTimeMillis();
            log.info("NLU circuit breaker: {} → CLOSED (recovered)", prev);
        }
    }

    /**
     * Called after a failed request. Increments failure counter and opens breaker if threshold reached.
     */
    public void recordFailure() {
        int failures = consecutiveFailures.incrementAndGet();
        State current = state;
        if (current == State.HALF_OPEN || failures >= failureThreshold) {
            state = State.OPEN;
            openedAt = System.currentTimeMillis();
            lastStateChangeAt = openedAt;
            log.warn("NLU circuit breaker: {} → OPEN after {} consecutive failures (threshold={})",
                    current, failures, failureThreshold);
        }
    }

    public State getState() {
        return state;
    }

    public int getConsecutiveFailures() {
        return consecutiveFailures.get();
    }
}
