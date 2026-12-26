package org.hsas.medicore;

import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import com.getcapacitor.BridgeActivity;
import com.getcapacitor.Plugin;
import com.getcapacitor.PluginCall;
import com.getcapacitor.PluginMethod;
import com.getcapacitor.annotation.CapacitorPlugin;

public class MainActivity extends BridgeActivity {
    @Override public void onCreate(Bundle state) {
        registerPlugin(Hospital.class);
        super.onCreate(state);
    }

    @CapacitorPlugin(name="Hospital")
    public static class Hospital extends Plugin {
        @PluginMethod public void open(PluginCall call) {
            Uri url = Uri.parse(call.getString("url", ""));
            if (!"https".equals(url.getScheme()) || url.getHost() == null ||
                url.getUserInfo() != null || !"/login".equals(url.getPath())) {
                call.reject("Use an HTTPS hospital address.");
                return;
            }
            getActivity().runOnUiThread(() -> {
                getActivity().startActivity(new Intent(getActivity(), HospitalActivity.class).setData(url));
                call.resolve();
            });
        }
    }
}
