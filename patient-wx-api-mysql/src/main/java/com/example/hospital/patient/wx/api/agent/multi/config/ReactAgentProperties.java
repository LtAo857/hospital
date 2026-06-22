package com.example.hospital.patient.wx.api.agent.multi.config;

import lombok.Data;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.stereotype.Component;

@Data
@Component
@ConfigurationProperties(prefix = "agent.multi.react-client")
public class ReactAgentProperties {
    private boolean enabled = true;
    private String endpoint = "http://127.0.0.1:8002/react-agent/chat";
    private int timeoutMillis = 15000;
}
