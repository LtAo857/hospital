package com.example.hospital.patient.wx.api.agent.multi.config;

import lombok.Data;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.stereotype.Component;

@Data
@Component
@ConfigurationProperties(prefix = "agent.multi")
public class MultiAgentProperties {
    private boolean enabled = true;
    private long sessionTtlMinutes = 30;
    private int maxHops = 8;
    private int guardRequestLimitPerMinute = 12;
    private long guardMinIntervalMillis = 1000L;
    private boolean modelParserEnabled = false;
    private String modelParserEndpoint = "http://127.0.0.1:8001/infer";
    private int modelParserTimeoutMillis = 800;
    private double modelParserMinConfidence = 0.75D;
    private int circuitBreakerFailureThreshold = 3;
    private long circuitBreakerCooldownMillis = 30000L;
}
