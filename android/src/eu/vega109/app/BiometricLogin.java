package eu.vega109.app;

import android.app.Activity;
import android.hardware.biometrics.BiometricManager;
import android.hardware.biometrics.BiometricPrompt;
import android.os.CancellationSignal;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;

import java.io.IOException;
import java.security.GeneralSecurityException;
import java.security.KeyStore;
import java.util.concurrent.Executor;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

/** API 30+. A fresh strong biometric authorizes exactly one Keystore operation. */
final class BiometricLogin {
    private static final String STORE="AndroidKeyStore";
    private static final String ALIAS="vega-session-v1";
    private static final int STRONG=BiometricManager.Authenticators.BIOMETRIC_STRONG;
    private static final String UNAVAILABLE="Настройте отпечаток пальца или другую сильную биометрию в Android.";
    private static final String INVALID="Не удалось открыть сессию. Войдите по паролю Vega.";
    private CancellationSignal pending;

    static boolean available(Activity activity) {
        BiometricManager manager=activity.getSystemService(BiometricManager.class);
        return manager!=null && manager.canAuthenticate(STRONG)==BiometricManager.BIOMETRIC_SUCCESS;
    }

    private static Cipher prepare(VegaClient client,boolean save) throws IOException,GeneralSecurityException {
        KeyStore store=KeyStore.getInstance(STORE);
        store.load(null);
        SecretKey key=(SecretKey)store.getKey(ALIAS,null);
        if(key==null && save) key=createKey();
        if(key==null) throw new GeneralSecurityException();
        Cipher cipher=Cipher.getInstance("AES/GCM/NoPadding");
        if(save) {
            try {
                cipher.init(Cipher.ENCRYPT_MODE,key);
            } catch(android.security.keystore.KeyPermanentlyInvalidatedException invalid) {
                cipher=Cipher.getInstance("AES/GCM/NoPadding");
                cipher.init(Cipher.ENCRYPT_MODE,createKey());
            }
        } else cipher.init(Cipher.DECRYPT_MODE,key,new GCMParameterSpec(128,client.nonce()));
        return cipher;
    }

    private static SecretKey createKey() throws GeneralSecurityException {
        KeyGenerator generator=KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES,STORE);
        generator.init(new KeyGenParameterSpec.Builder(ALIAS,
                KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                .setKeySize(256)
                .setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .setUserAuthenticationRequired(true)
                .setUserAuthenticationParameters(0,KeyProperties.AUTH_BIOMETRIC_STRONG)
                .setInvalidatedByBiometricEnrollment(true).build());
        return generator.generateKey();
    }

    void cancel() {
        CancellationSignal signal=pending;
        pending=null;
        if(signal!=null) signal.cancel();
    }

    void request(Activity activity,Executor worker,VegaClient client,boolean save,
                 Runnable success,VegaClient.Callback<String> failure) {
        cancel();
        if(!available(activity)) { failure.accept(UNAVAILABLE); return; }
        CancellationSignal signal=new CancellationSignal();
        pending=signal;
        worker.execute(()->{
            try {
                Cipher cipher=prepare(client,save);
                activity.runOnUiThread(()->{
                    if(signal!=pending || activity.isFinishing()) return;
                    try {
                        prompt(activity,client,save,cipher,signal,success,failure);
                    } catch(RuntimeException unavailable) {
                        failed(signal,UNAVAILABLE,failure);
                    }
                });
            } catch(GeneralSecurityException | IOException | RuntimeException error) {
                activity.runOnUiThread(()->failed(signal,save?UNAVAILABLE:INVALID,failure));
            }
        });
    }

    private void failed(CancellationSignal signal,String reason,VegaClient.Callback<String> failure) {
        if(pending!=signal) return;
        pending=null;
        failure.accept(reason);
    }

    private void prompt(Activity activity,VegaClient client,boolean save,Cipher cipher,CancellationSignal signal,
                        Runnable success,VegaClient.Callback<String> failure) {
        Executor ui=activity.getMainExecutor();
        BiometricPrompt dialog=new BiometricPrompt.Builder(activity)
                .setAllowedAuthenticators(STRONG)
                .setTitle(save?"Защитить сессию Vega":"Войти в Vega")
                .setSubtitle(client.address())
                .setNegativeButton("Отмена",ui,(d,which)->failed(signal,"Подтверждение отменено",failure))
                .build();
        dialog.authenticate(new BiometricPrompt.CryptoObject(cipher),signal,ui,new BiometricPrompt.AuthenticationCallback(){
            @Override public void onAuthenticationError(int code,CharSequence message) {
                failed(signal,message.toString(),failure);
            }
            @Override public void onAuthenticationSucceeded(BiometricPrompt.AuthenticationResult result) {
                if(pending!=signal) return;
                try {
                    if(result.getCryptoObject()==null || result.getCryptoObject().getCipher()!=cipher)
                        throw new GeneralSecurityException();
                    if(save) client.protect(cipher);
                    else client.unlock(cipher);
                } catch(GeneralSecurityException | RuntimeException error) {
                    failed(signal,save?"Не удалось защитить сессию":INVALID,failure);
                    return;
                }
                pending=null;
                success.run();
            }
        });
    }
}
